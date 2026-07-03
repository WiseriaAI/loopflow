# Loopflow MCP Server — 设计

**状态**:设计定稿,待 writing-plans。
**关联**:实现 [[Spec]] §8 长皮里的「CC 插件 = core + MCP 包装」的**测试期最小形态**。

## 1. 概述与目标

给交互态 Claude Code(三层调用链里的 L1)一层 MCP 工具面,让它用**原生工具**注册和管理 Loop,测试期不必手敲 CLI。

一个薄皮 `loopflow/mcp.py`,与 `cli.py` 完全平级:都是 `core` 的封装,业务逻辑仍只在 `core` 一处。stdio MCP server,用官方 Python SDK 的 `FastMCP`,把 core 的 14 个管理函数暴露成工具。

**本次范围**:只做 MCP server + 手动注册(测试期)。**不做**:PyPI 发布、marketplace、`/plugin install` 打包、鉴权(见 §7 非目标)。

## 2. 架构

```
 core.py  ──┬── cli.py    (argparse,已有)
            ├── daemon.py  (轮询执行,已有)
            └── mcp.py     (FastMCP server,本次新增)  ← L1 交互态 Claude 用
```

- **只管理不执行**:`mcp.py` 只读写共享的 `~/.loopflow/loopflow.db`(与 CLI/daemon 同一个 WAL 文件,零协议 IPC)。真正跑 Loop 的仍是 daemon(launchd 单独起)。MCP server 崩溃不影响 daemon。
- **连接**:每个工具调用内部 `core.connect(core.db_path())` 开一个连接(照抄 CLI 的 `_conn()` 模式),用完随进程调用结束回收;避开长连接的 sqlite 线程安全问题。
- **共享配置**:server 读同一个 `LOOPFLOW_HOME` 环境变量,自动命中 daemon/CLI 那个 DB,零额外配置。
- **依赖**:`FastMCP` 来自 `mcp` 包 —— 新依赖,但**只进可选 extra**,`core` 仍零运行时依赖。不手搓 JSON-RPC(重造协议 = 维护负担)。

## 3. 工具面(14 个)

每个工具 = 一个 `@mcp.tool()` 装饰的函数,内部调 `core.*`,返回 **JSON 可序列化**结构。`sqlite3.Row` 经 `dict(r)` 转 dict。

### 返回约定(统一)

- **读工具**:直接返回数据(dict 或 list[dict])。查单个未命中 → `{"error": "<msg>"}`。
- **写工具**:返回小状态 dict(见各条)。
- **任何异常**:捕获后返回 `{"error": "<str(e)>"}`,不让 server 抛栈崩溃。

### 读(7)

| 工具 | → core | 返回 |
|---|---|---|
| `list_loops()` | `list_loops(conn)` | `list[dict]`(每个 loop 行) |
| `get_loop(id)` | `get_loop(conn, id)` | loop `dict`;未命中 → `{"error": "loop <id> not found"}` |
| `list_workflows()` | `list_workflows(conn)` | `list[dict]` |
| `get_workflow_status(wf_id)` | `get_workflow_status(conn, wf_id)` | `{"workflow": dict\|None, "loops": [{"loop_id","last_status","last_exit_code","last_summary"}, ...]}` |
| `status()` | `status(conn)` | `{"pending","done","dead","waiting_human"}` |
| `query_history(loop_id=None, limit=50)` | `query_history(conn, loop_id, limit)` | `list[dict]`(event 行) |
| `list_events(status=None)` | `list_events(conn, status)` | `list[dict]`(event 行) |

### 写 / 管理(7)

| 工具 | → core | 返回 / 备注 |
|---|---|---|
| `register_loop(id, trigger, agent, prompt, gate=False, workflow_id=None, workdir=None, timeout=None)` | `register_loop(...)` | `{"ok": true, "id": id}`;`trigger`=`"cron:…"`/`"event:…"` 原样透传给 core;坏 trigger(`ValueError`)/ 重复 id(`IntegrityError`)→ `{"error": ...}` |
| `update_loop(id, trigger=None, agent=None, prompt=None, gate=None, workflow_id=None, workdir=None, timeout=None)` | `update_loop(conn, id, **provided)` | 仅传的(非 None)字段才改;`trigger` 若给,工具层拆成 `trigger_type`/`trigger_value` 再传(core 白名单用拆开的列);坏 trigger → `{"error": ...}`。成功 → `{"ok": true, "id": id}` |
| `remove_loop(id)` | `remove_loop(conn, id)` | `{"ok": true, "id": id}` |
| `create_workflow(id, name)` | `create_workflow(conn, id, name)` | `{"ok": true, "id": id}`;重复 id → `{"error": ...}` |
| `emit_event(type, payload=None, dedup_key=None)` | `emit_event(conn, type, payload, dedup_key)` | 成功 → `{"event_id": <int>}`;dedup 撞车(core 返回 None)→ `{"deduped": true, "event_id": null}` |
| `ack(event_id)` | `ack(conn, event_id)` | `{"ok": true, "event_id": event_id}`(放行 gate) |
| `replay(event_id)` | `replay(conn, event_id)` | `{"ok": true, "event_id": event_id}`(死信重入队) |

**未纳入**(进程级 / daemon 内部,刻意不暴露):`setup`、`run`、`mark`、`bump_attempts`、`record_run`。

### `update_loop` 的 trigger 拆分(明确)

```python
def update_loop(id, trigger=None, agent=None, prompt=None, gate=None,
                workflow_id=None, workdir=None, timeout=None):
    fields = {}
    if trigger is not None:
        ttype, sep, tval = trigger.partition(":")
        if not sep or ttype not in ("cron", "event"):
            return {"error": f"trigger 必须是 'cron:...' 或 'event:...',得到 {trigger!r}"}
        fields["trigger_type"] = ttype
        fields["trigger_value"] = tval
    for k, v in (("agent", agent), ("prompt", prompt), ("gate", gate),
                 ("workflow_id", workflow_id), ("workdir", workdir), ("timeout", timeout)):
        if v is not None:
            fields[k] = int(v) if k == "gate" else v
    # ... core.update_loop(conn, id, **fields) 内，try/except 包 sqlite 错误
```

## 4. 横切细节

- **Row→dict**:helper `_rows(rows) = [dict(r) for r in rows]`、`_row(r) = dict(r) if r else None`。
- **错误处理**:一个小装饰器或每个写工具内 `try/except (ValueError, sqlite3.IntegrityError) as e: return {"error": str(e)}`。补上最终 review 指出的「CLI 对重复 id/坏 trigger 抛 traceback」——MCP 层这里做对。
- **入口**:`loopflow/mcp.py` 顶部 `mcp = FastMCP("loopflow")`,底部 `def main(): mcp.run()` + `if __name__ == "__main__": main()`。`python -m loopflow.mcp` 可跑。
- **注册进 Claude Code(测试期手动)**:
  ```bash
  claude mcp add loopflow -- python -m loopflow.mcp
  ```
  或 `.mcp.json` 片段:
  ```json
  { "mcpServers": { "loopflow": { "command": "python", "args": ["-m", "loopflow.mcp"] } } }
  ```
  server 继承当前环境的 `LOOPFLOW_HOME`,自动读同一 DB。

## 5. 测试

- `FastMCP` 的 `@mcp.tool()` 装饰后函数仍可直接调用,`tests/test_mcp.py` 直接 import 工具函数、调用、断言真实 DB 状态(照 `test_cli.py` 的 `monkeypatch.setenv("LOOPFLOW_HOME", tmp)` 套路,无 mock)。
- 文件顶 `pytest.importorskip("mcp")` —— 没装 `mcp` extra 的环境优雅跳过,现有 45 项测试不受影响。
- 覆盖:
  - `register_loop` → `list_loops` → `get_loop` → `update_loop`(含改 trigger)→ `remove_loop` 一轮,断言 DB 落值。
  - `create_workflow` → `get_workflow_status` 含成员 loop。
  - `emit_event` → `status` → `query_history`;`emit_event` 同 dedup_key 第二次返回 `{"deduped": true}`。
  - `ack` / `replay` 改事件状态。
  - `register_loop` 重复 id → `{"error": ...}`;坏 trigger → `{"error": ...}`;`get_loop` 未命中 → `{"error": ...}`。

## 6. 依赖

- `pyproject.toml` 加:`[project.optional-dependencies] mcp = ["mcp"]`;并把 `mcp` 也加进 `dev`(让 `test_mcp.py` 在 CI/本地 dev 环境能跑)。
- `core` / `daemon` / `cli` 仍零运行时依赖。

## 7. 非目标(刻意不做)

- ❌ PyPI 发布、`uvx loopflow` 分发。
- ❌ plugin manifest / marketplace / `/plugin install` 打包。
- ❌ 通过 MCP 启动/停止 daemon(daemon 仍 launchd/CLI 单独起)。
- ❌ 鉴权 / 多用户 / 远程 transport(仅本机 stdio)。
- ❌ 暴露 daemon 内部 helper(`mark`/`bump_attempts`/`record_run`)。

以上都是内核跑顺、真要"长皮成品"时才做的,本次测试期不碰。
