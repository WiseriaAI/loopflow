# Loopflow MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给交互态 Claude Code(L1)一层 MCP 工具面(`loopflow/mcp.py`),用原生工具管理 Loop,测试期不必手敲 CLI。

**Architecture:** 新增薄皮 `loopflow/mcp.py`,与 `cli.py` 平级——都是 `core` 的封装,业务逻辑仍只在 core 一处。stdio MCP server,用官方 SDK 的 `FastMCP`,把 core 的 14 个管理函数(7 读 + 7 写)暴露成工具。只读写共享的 `~/.loopflow/loopflow.db`(与 daemon/CLI 同一 WAL 文件),只管理不执行;真正跑 Loop 的仍是 daemon。

**Tech Stack:** Python 3.11+、`mcp` 包的 `FastMCP`(仅进可选 extra,core 仍零运行时依赖)、pytest。

## Global Constraints

- **Python `>=3.11`**。
- **`core` / `daemon` / `cli` 仍零运行时依赖** —— `mcp` 只进 `[project.optional-dependencies]` 的 `mcp` 与 `dev`。
- **只管理不执行** —— mcp.py 只读写共享 DB,不跑 Loop(daemon 单独起)。
- **共享配置** —— server 读同一个 `LOOPFLOW_HOME`(默认 `~/.loopflow`),自动命中 daemon/CLI 那个 DB。
- **每个工具调用开一个连接** —— `core.connect(core.db_path())`(照抄 CLI 的 `_conn()`),避开长连接线程安全问题。
- **返回 JSON 可序列化** —— `sqlite3.Row` 经 `dict(r)` 转 dict;读工具返回数据,写工具返回小状态 dict,任何 `ValueError`/`sqlite3.IntegrityError` → `{"error": str(e)}`(不让 server 崩)。
- **绝对导入** —— `from mcp.server.fastmcp import FastMCP` 解析的是 PyPI 的 `mcp` 包,不与 `loopflow.mcp` 冲突(Python 3 绝对导入)。
- **不暴露** —— `setup`/`run`(进程级)、`mark`/`bump_attempts`/`record_run`(daemon 内部)。

---

## File Structure

```
pyproject.toml                 # 改:加 mcp extra + 把 mcp 加进 dev
loopflow/mcp.py                # 新:FastMCP server(helpers + 14 tools + main)
tests/test_mcp.py              # 新:工具函数直调 + 真实 DB 断言(顶部 importorskip)
README.md                      # 改:加 "MCP server(Agent 管 Loop)" 使用小节
```

`loopflow/mcp.py` 单一职责:MCP 封装。所有业务读写走 `core.*`,mcp.py 自身只做参数映射、Row→dict、错误包装。

---

### Task 1: 依赖 + server 骨架 + 7 个读工具

**Files:**
- Modify: `pyproject.toml`(`[project.optional-dependencies]`)
- Create: `loopflow/mcp.py`
- Test: `tests/test_mcp.py`

**Interfaces:**
- Consumes(均已存在于 core):`core.connect(path)`、`core.db_path()`、`core.list_loops(conn)`、`core.get_loop(conn, id)`、`core.list_workflows(conn)`、`core.get_workflow_status(conn, wf_id)`、`core.status(conn)`、`core.query_history(conn, loop_id=None, limit=50)`、`core.list_events(conn, status=None)`。用于播种测试:`core.register_loop`、`core.create_workflow`、`core.emit_event`、`core.record_run`。
- Produces:
  - `loopflow.mcp.mcp` —— `FastMCP("loopflow")` 实例。
  - `loopflow.mcp.main()` —— `mcp.run()`(stdio)。`python -m loopflow.mcp` 可跑。
  - helpers `_conn()`、`_rows(rows)`、`_row(r)`。
  - 7 个读工具(装饰后仍可直接调用):`list_loops()`、`get_loop(id)`、`list_workflows()`、`get_workflow_status(wf_id)`、`status()`、`query_history(loop_id=None, limit=50)`、`list_events(status=None)`。

- [ ] **Step 1: 加依赖**

把 `pyproject.toml` 的 optional-dependencies 段改成:

```toml
[project.optional-dependencies]
dev = ["pytest", "mcp"]
mcp = ["mcp"]
```

装上:`python3.11 -m pip install -e ".[dev]"`(注意用 python3.11 —— 系统 python3 可能是 3.9,缺 tomllib/mcp)。

- [ ] **Step 2: 写失败测试**

`tests/test_mcp.py`:

```python
import pytest

pytest.importorskip("mcp")  # 没装 mcp extra 的环境优雅跳过

from loopflow import core, mcp as lfmcp


def test_server_object_and_main():
    assert lfmcp.mcp.name == "loopflow"
    assert callable(lfmcp.main)


def test_list_and_get_loop(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    core.register_loop(conn, "triage", "cron:* * * * *", "claude", "分诊")
    conn.close()
    assert [l["id"] for l in lfmcp.list_loops()] == ["triage"]
    assert lfmcp.get_loop("triage")["agent"] == "claude"
    assert "error" in lfmcp.get_loop("nope")


def test_status_history_events(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    eid = core.emit_event(conn, "go", payload="x")
    core.record_run(conn, eid, "triage", 0, "EMIT ready x")
    conn.close()
    assert lfmcp.status()["pending"] == 1
    hist = lfmcp.query_history(loop_id="triage")
    assert len(hist) == 1 and hist[0]["exit_code"] == 0
    assert len(lfmcp.list_events()) == 1


def test_workflow_status_tool(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    core.create_workflow(conn, "pipe", "线")
    core.register_loop(conn, "t", "cron:* * * * *", "claude", "p", workflow_id="pipe")
    conn.close()
    st = lfmcp.get_workflow_status("pipe")
    assert st["workflow"]["name"] == "线"
    assert [l["loop_id"] for l in st["loops"]] == ["t"]
```

- [ ] **Step 3: 跑测试确认失败**

Run: `python3.11 -m pytest tests/test_mcp.py -q`
Expected: FAIL —— `ModuleNotFoundError: No module named 'loopflow.mcp'`(collection error)。

- [ ] **Step 4: 写最小实现**

`loopflow/mcp.py`:

```python
import sqlite3

from mcp.server.fastmcp import FastMCP

from loopflow import core

mcp = FastMCP("loopflow")


def _conn():
    return core.connect(core.db_path())


def _rows(rows):
    return [dict(r) for r in rows]


def _row(r):
    return dict(r) if r else None


@mcp.tool()
def list_loops() -> list:
    """列出所有 Loop。"""
    return _rows(core.list_loops(_conn()))


@mcp.tool()
def get_loop(id: str) -> dict:
    """按 id 读取单个 Loop;未命中返回 {"error": ...}。"""
    return _row(core.get_loop(_conn(), id)) or {"error": f"loop {id} not found"}


@mcp.tool()
def list_workflows() -> list:
    """列出所有 Workflow。"""
    return _rows(core.list_workflows(_conn()))


@mcp.tool()
def get_workflow_status(wf_id: str) -> dict:
    """查 Workflow 整体状态(成员 Loop + 最近结果)。"""
    return core.get_workflow_status(_conn(), wf_id)


@mcp.tool()
def status() -> dict:
    """事件状态计数:pending/done/dead/waiting_human。"""
    return core.status(_conn())


@mcp.tool()
def query_history(loop_id: str | None = None, limit: int = 50) -> list:
    """查最近运行历史,可按 loop_id 过滤。"""
    return _rows(core.query_history(_conn(), loop_id=loop_id, limit=limit))


@mcp.tool()
def list_events(status: str | None = None) -> list:
    """列出事件,可按状态过滤。"""
    return _rows(core.list_events(_conn(), status=status))


def main():
    mcp.run()


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: 跑测试确认通过 + 启动 smoke**

Run: `python3.11 -m pytest tests/test_mcp.py -q`
Expected: PASS(4 passed)。

启动 smoke(确认 server 能起来;`--help` 不适用,用超时启动再杀):

Run: `python3.11 -c "from loopflow import mcp; print(mcp.mcp.name)"`
Expected: 打印 `loopflow`(import + 实例化无异常)。

- [ ] **Step 6: 跑全量确认无回归**

Run: `python3.11 -m pytest -q`
Expected: PASS(原 45 + 新 4 = 49 passed)。

- [ ] **Step 7: 提交**

```bash
git add pyproject.toml loopflow/mcp.py tests/test_mcp.py
git commit -m "feat: MCP server 骨架 + 7 个读工具(FastMCP)"
```

---

### Task 2: 7 个写/管理工具 + 错误处理 + README

**Files:**
- Modify: `loopflow/mcp.py`(加 `from contextlib import closing`;把 Task 1 的 7 个读工具改成用 `with closing(_conn()) as conn:` 关连接;在 `main()` 之前追加 7 个写工具,同样用 `with closing`)
- Modify: `tests/test_mcp.py`(追加写工具测试)
- Modify: `README.md`(加 MCP 使用小节)

**为什么改读工具:** MCP server 是**长命进程**(整个会话常驻)。Task 1 的 `_conn()` 每次调用开连接却不关,长会话会撞 macOS FD 软上限(256)→ `too many open files`。用 stdlib `contextlib.closing` 每次调用后关掉即可(CLI 无此问题因每命令是短命进程)。

**Interfaces:**
- Consumes:`core.register_loop(conn, id, trigger, agent, prompt, gate=False, workflow_id=None, workdir=None, timeout=None)`、`core.update_loop(conn, id, **fields)`(白名单列含 `trigger_type`/`trigger_value`/`agent`/`prompt`/`gate`/`workflow_id`/`workdir`/`timeout`)、`core.remove_loop(conn, id)`、`core.create_workflow(conn, id, name)`、`core.emit_event(conn, type, payload=None, dedup_key=None) -> int|None`、`core.ack(conn, event_id)`、`core.replay(conn, event_id)`、`core.mark(conn, event_id, status)`(仅测试播种用)。Task 1 的 `_conn()`/`_rows()`/`_row()`。
- Produces:7 个写工具:`register_loop(...)`、`update_loop(...)`、`remove_loop(id)`、`create_workflow(id, name)`、`emit_event(type, payload=None, dedup_key=None)`、`ack(event_id)`、`replay(event_id)`。全部 14 个工具(含 Task 1 的读工具)统一用 `with closing(_conn()) as conn:`。返回约定见 Global Constraints。

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_mcp.py`:

```python
def test_register_update_remove(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    assert lfmcp.register_loop("triage", "cron:* * * * *", "claude", "分诊")["ok"]
    assert lfmcp.get_loop("triage")["trigger_value"] == "* * * * *"
    assert lfmcp.update_loop("triage", trigger="event:go", prompt="new")["ok"]
    l = lfmcp.get_loop("triage")
    assert l["trigger_type"] == "event" and l["trigger_value"] == "go" and l["prompt"] == "new"
    assert lfmcp.remove_loop("triage")["ok"]
    assert "error" in lfmcp.get_loop("triage")


def test_register_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")
    assert "error" in lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")  # 重复 id
    assert "error" in lfmcp.register_loop("b", "hourly", "claude", "p")          # 坏 trigger


def test_update_bad_trigger(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")
    assert "error" in lfmcp.update_loop("a", trigger="nope")


def test_workflow_and_emit_dedup(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    assert lfmcp.create_workflow("pipe", "线")["ok"]
    assert "error" in lfmcp.create_workflow("pipe", "again")             # 重复 id
    r1 = lfmcp.emit_event("go", payload="x", dedup_key="k1")
    assert isinstance(r1["event_id"], int)
    r2 = lfmcp.emit_event("go", payload="x", dedup_key="k1")
    assert r2["deduped"] is True and r2["event_id"] is None


def test_ack_replay(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    eid = core.emit_event(conn, "go")
    core.mark(conn, eid, "dead")
    conn.close()
    assert lfmcp.status()["dead"] == 1
    assert lfmcp.replay(eid)["ok"]
    assert lfmcp.status() == {"pending": 1, "done": 0, "dead": 0, "waiting_human": 0}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3.11 -m pytest tests/test_mcp.py -q -k "register or update or workflow or ack"`
Expected: FAIL —— `AttributeError: module 'loopflow.mcp' has no attribute 'register_loop'`。

- [ ] **Step 3a: 加 import + 把读工具改用 `with closing`**

在 `loopflow/mcp.py` 顶部 import 区加一行(`import sqlite3` 已在 Task 1 顶部,保留——写工具要用):

```python
from contextlib import closing
```

把 Task 1 的 7 个读工具**逐个改成** `with closing(_conn()) as conn:` 形态(连接用完即关,避免长会话 FD 泄漏)。改完后 7 个读工具是:

```python
@mcp.tool()
def list_loops() -> list:
    """列出所有 Loop。"""
    with closing(_conn()) as conn:
        return _rows(core.list_loops(conn))


@mcp.tool()
def get_loop(id: str) -> dict:
    """按 id 读取单个 Loop;未命中返回 {"error": ...}。"""
    with closing(_conn()) as conn:
        return _row(core.get_loop(conn, id)) or {"error": f"loop {id} not found"}


@mcp.tool()
def list_workflows() -> list:
    """列出所有 Workflow。"""
    with closing(_conn()) as conn:
        return _rows(core.list_workflows(conn))


@mcp.tool()
def get_workflow_status(wf_id: str) -> dict:
    """查 Workflow 整体状态(成员 Loop + 最近结果)。"""
    with closing(_conn()) as conn:
        return core.get_workflow_status(conn, wf_id)


@mcp.tool()
def status() -> dict:
    """事件状态计数:pending/done/dead/waiting_human。"""
    with closing(_conn()) as conn:
        return core.status(conn)


@mcp.tool()
def query_history(loop_id: str | None = None, limit: int = 50) -> list:
    """查最近运行历史,可按 loop_id 过滤。"""
    with closing(_conn()) as conn:
        return _rows(core.query_history(conn, loop_id=loop_id, limit=limit))


@mcp.tool()
def list_events(status: str | None = None) -> list:
    """列出事件,可按状态过滤。"""
    with closing(_conn()) as conn:
        return _rows(core.list_events(conn, status=status))
```

- [ ] **Step 3b: 在 `def main():` 之前追加 7 个写工具(同样用 `with closing`)**

```python
@mcp.tool()
def register_loop(id: str, trigger: str, agent: str, prompt: str,
                  gate: bool = False, workflow_id: str | None = None,
                  workdir: str | None = None, timeout: int | None = None) -> dict:
    """注册一个 Loop。trigger 形如 'cron:0 */6 * * *' 或 'event:ready'。"""
    try:
        with closing(_conn()) as conn:
            core.register_loop(conn, id, trigger, agent, prompt, gate=gate,
                               workflow_id=workflow_id, workdir=workdir, timeout=timeout)
        return {"ok": True, "id": id}
    except (ValueError, sqlite3.IntegrityError) as e:
        return {"error": str(e)}


@mcp.tool()
def update_loop(id: str, trigger: str | None = None, agent: str | None = None,
                prompt: str | None = None, gate: bool | None = None,
                workflow_id: str | None = None, workdir: str | None = None,
                timeout: int | None = None) -> dict:
    """改 Loop 的部分字段(只传的才改)。trigger 形如 'cron:...'/'event:...'。"""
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
    try:
        with closing(_conn()) as conn:
            core.update_loop(conn, id, **fields)
        return {"ok": True, "id": id}
    except (ValueError, sqlite3.IntegrityError) as e:
        return {"error": str(e)}


@mcp.tool()
def remove_loop(id: str) -> dict:
    """删除一个 Loop。"""
    with closing(_conn()) as conn:
        core.remove_loop(conn, id)
    return {"ok": True, "id": id}


@mcp.tool()
def create_workflow(id: str, name: str) -> dict:
    """新建一个 Workflow(命名归组)。"""
    try:
        with closing(_conn()) as conn:
            core.create_workflow(conn, id, name)
        return {"ok": True, "id": id}
    except sqlite3.IntegrityError as e:
        return {"error": str(e)}


@mcp.tool()
def emit_event(type: str, payload: str | None = None,
               dedup_key: str | None = None) -> dict:
    """手动注入一个事件;dedup_key 撞车则丢弃。"""
    with closing(_conn()) as conn:
        eid = core.emit_event(conn, type, payload=payload, dedup_key=dedup_key)
    if eid is None:
        return {"deduped": True, "event_id": None}
    return {"event_id": eid}


@mcp.tool()
def ack(event_id: int) -> dict:
    """放行一个 gate 挂起的事件。"""
    with closing(_conn()) as conn:
        core.ack(conn, event_id)
    return {"ok": True, "event_id": event_id}


@mcp.tool()
def replay(event_id: int) -> dict:
    """把死信事件重新入队。"""
    with closing(_conn()) as conn:
        core.replay(conn, event_id)
    return {"ok": True, "event_id": event_id}
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3.11 -m pytest tests/test_mcp.py -q`
Expected: PASS(4 + 5 = 9 passed)。

- [ ] **Step 5: 更新 README**

在 `README.md` 里 `## 安装与使用(v0)` 小节末尾(EMIT 约定段之后、`## 状态` 之前)插入:

```markdown
### MCP server(让 Agent 管 Loop)

交互态 Claude Code 可用原生工具管理 Loop,不必手敲 CLI。装 MCP extra 后注册:

```bash
pip install -e ".[mcp]"
claude mcp add loopflow -- python -m loopflow.mcp
```

或写进 `.mcp.json`:

```json
{ "mcpServers": { "loopflow": { "command": "python", "args": ["-m", "loopflow.mcp"] } } }
```

server 读同一个 `LOOPFLOW_HOME`,自动命中 daemon/CLI 那个 DB。暴露 14 个工具:
`list_loops`/`get_loop`/`register_loop`/`update_loop`/`remove_loop`、
`list_workflows`/`get_workflow_status`/`create_workflow`、
`emit_event`/`list_events`/`status`/`query_history`/`ack`/`replay`。
只管理不执行——真正跑 Loop 的仍是 daemon(`loopflow run`)。
```

- [ ] **Step 6: 跑全量确认无回归**

Run: `python3.11 -m pytest -q`
Expected: PASS(45 + 9 = 54 passed)。

- [ ] **Step 7: 提交**

```bash
git add loopflow/mcp.py tests/test_mcp.py README.md
git commit -m "feat: MCP 写/管理工具(register/update/remove/wf/emit/ack/replay)+ README"
```

---

## Self-Review

**1. Spec 覆盖:**

| 设计节 | 落在 |
|---|---|
| §2 架构(薄皮 mcp.py、共享 DB、只管理、每调用开连接) | Task 1(`_conn`/骨架)、Global Constraints |
| §3 读工具(7) | Task 1 |
| §3 写工具(7)+ update trigger 拆分 + emit dedup 返回 | Task 2 |
| §4 Row→dict / 错误处理 / 入口 main / 注册 | Task 1(`_rows`/`_row`/`main`)、Task 2(try/except)、Task 2 Step 5(README 注册) |
| §5 测试(importorskip + 直调工具 + 真实 DB) | Task 1/2 测试 |
| §6 依赖(mcp extra + dev) | Task 1 Step 1 |
| §7 非目标 | 未实现即满足;不暴露 setup/run/内部 helper(工具清单未含) |

**2. Placeholder 扫描:** 无 TBD / 空实现;每个 code step 均含完整可运行代码。

**3. 类型一致性:** 工具签名与 core 实际签名对齐——`register_loop` 透传合并 `trigger`(core.register_loop 内部拆);`update_loop` 在工具层把 `trigger` 拆成 `trigger_type`/`trigger_value` 再传(core.update_loop 白名单用拆开的列);`emit_event` 返回 `int|None` → 工具区分 `{"event_id":int}` / `{"deduped":true}`。`_conn`/`_rows`/`_row` 在 Task 1 定义、Task 2 复用,名字一致。
