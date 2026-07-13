# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 命令

- 安装(含 dev/mcp extra):`python3.11 -m pip install -e ".[dev]"`
- **回归(每次功能改动后必跑)**:`./scripts/regression.sh` — 装依赖(校验打包)+ 全量 pytest。换解释器 `PYTHON=python3.12 ./scripts/regression.sh`;额外参数透传给 pytest。
- 单测:`python3.11 -m pytest tests/test_core.py::test_xxx`,或按名 `-k cron`。
- 要求 Python ≥ 3.11(用了 `tomllib`)。

## 架构

终端原生的 Loop 编排**协调层**。三层调用链:L1 交互态 Claude Code → **L2 本仓库(协调)** → L3 headless runner(`claude -p` / `codex exec`)。L2 只调度不干活,真正执行的是被拉起的 L3 agent。

五个模块,单向依赖 `mcp/cli/daemon/web → core`:

- **`core.py`** — 唯一状态源。SQLite schema(四表:`loops` / `workflows` / `events` / `meta`)+ 所有读写函数,外加纯函数:`cron_due`(自实现 cron 匹配)、`parse_emits` / `grep_emit`(解析 EMIT)、`render_prompt`、agent 配置探测/读写。**改数据行为改这里**,上层只是薄壳。
- **`daemon.py`** — 常驻轮询。`poll_once` 是核心状态机(见下);`exec_agent` 用 `subprocess.run` 起真 L3(`{prompt}` token 单参替换,超时返回 124)。`run()` 循环调 `poll_once`,`sleep`/`once` 可注入便于测试。
- **`cli.py`** — argparse 子命令(`run`/`setup`/`loop`/`wf`/`emit`/`status`/`web`/`ack`/`replay`/`history`)+ launchd plist 生成。
- **`mcp.py`** — FastMCP server,14 个工具让交互态 agent 管 Loop。**只管理不执行**,跑 Loop 仍靠 daemon。每工具用 `closing(_conn())` 独立连接(避免 FD 泄漏)。
- **`web.py`** — 只读看板。`loopflow web` 起 stdlib `http.server`(只绑 127.0.0.1:8787),服务端拼 HTML,零依赖零构建。`render_page(conn, now=None, probe=None)` 是纯函数(测试直接调,不起 server);`health()` 判五态(ok/busy/stalled/down/crashloop)。`Handler` 每请求用 `closing(core.connect(...))` 开关连接(`with sqlite3.connect(...)` 只提交不关连接,MCP 踩过同一个 FD 泄漏坑)。因果链渲染按趟 memo(`_chain_cached`)+ 长链截断(`_clip_chain`,头3+本条±2+尾3),否则一条 runaway loop 攒出的长链会让看板每次刷页发几十万条 SQL。**只读不写**——ack/replay/emit/增删 loop 仍走 CLI。

它们共享同一 DB:`LOOPFLOW_HOME`(默认 `~/.loopflow`)/`loopflow.db`。

## 必须理解的不变式

- **EMIT 契约**:事件流转靠 L3 agent 在 stdout 打印 `EMIT <type> <payload>`。daemon 只在 `exit_code==0` 时解析并 emit 下游事件。agent 无需集成 loopflow,把 EMIT 指令写进 Loop 的 `--prompt` 即可。
- **保持 pipeline 无环**:v0 无环检测。若 Loop EMIT 了自身触发类型(或构成 A→B→A 环),daemon 每轮(~5s)拉起一次**付费调用永不停止**。Loop 只能 EMIT *下游* 事件类型。
- **`poll_once` 状态机顺序**:① cron 到点 → 投递 `__cron__<loop_id>` 事件(`dedup_key={loop_id}:{分钟}` 保证每分钟至多一条)② 遍历 `pending` 快照:**journal 命中短路排在最前**——`exit_code==0 && loop_id` 说明既往已成功执行(崩溃在 `mark` 前),补发下游 EMIT + 标 `done`,不重跑 agent、不看拓扑是否还匹配得上;其余按序:无订阅 Loop → `done`;`attempts>=MAX_ATTEMPTS` → `dead`(F8 死信);`gate && !acked` → `waiting_human`(F9 人机 gate);unknown agent → `dead`;跑成功 → 解析 EMIT + `done`,失败 → `bump_attempts` 下轮重试。本轮新 emit 的事件下轮才处理。
- **事件生命周期**:`pending → done / dead / waiting_human`。`ack` 放行 gate,`replay` 把死信重置回 pending。
- **一事件配一 Loop**:`_match_loop` 取首个订阅该事件类型的 Loop。fan-out 用不同事件名。
- **心跳与 running 标记**:`poll_once` 每轮 `core.beat()` 写 `meta.last_poll_at`;拉起 agent 前后用 `core.set_running()` 标记(`try/finally` 兜异常)。**这是唯一能区分「长跑 agent 阻塞轮询」与「轮询卡死」的信号**——`exec_agent` 是同步 `subprocess.run`,agent 跑 10 分钟期间心跳必然陈旧,没有 running 标记看板就会误报停摆。
- **因果链**:下游 emit 带 `causation_id=<触发它的事件 id>`;根事件(cron / `loopflow emit` / MCP)的 `causation_id` 为 NULL。**`causation_id IS NULL` 即一趟流程的起点**(ADR-0003:流程实例不设实体,由因果链根标识)。`core.event_chain(conn, event_id)` 从任一节点还原整条链。**DDL 顺序是个坑**:`init_schema` 必须 `executescript(SCHEMA)` → 保护性 `ALTER TABLE ADD COLUMN causation_id` → 保护性 `CREATE INDEX`。索引绝不能写进 `SCHEMA` 常量——那样它会在补列之前跑,存量库上给不存在的列建索引会 `OperationalError`,`core.connect()` 抛异常,cli/mcp/daemon/web 全线开不了机(回归测试:`tests/test_core.py::test_connect_upgrades_legacy_db_without_causation_id`)。
- 可调环境变量:`LOOPFLOW_MAX_ATTEMPTS`(默认 3)、`LOOPFLOW_POLL_INTERVAL`(默认 5s)。

## 保活

`loopflow setup` 在 macOS 生成 `~/Library/LaunchAgents/com.loopflow.daemon.plist`(用 `loopflow` **绝对路径** + `KeepAlive`/`RunAtLoad`)。ProgramArguments 必须绝对路径 —— launchd 用最小 PATH,相对名找不到会退 78。非 macOS 用 systemd / nohup 常驻 `loopflow run`。

`agents.toml` 的命令模板也必须是绝对路径 —— 和 plist 的 ProgramArguments 同一个坑(launchd 最小 PATH)。`detect_agents()` 已经这么做了。

## 测试约定

`conftest.py` 提供 `db` fixture(tmp_path 建库)。测试注入 `run=` 假 agent、`sleep=`/`once=` 控制循环,避免真起 subprocess/常驻。自动化够不到的实盘验收见 `docs/acceptance-manual.md`(真 `claude -p` headless 契约、launchd 保活等,手动逐条勾)。

## 文档目录

概念与决策的权威在本 repo,不在 obsidian:

- **`CONTEXT.md`**(根)— 词汇表,项目术语的唯一权威(事件/Loop/Run/Workflow/EMIT 等)。用词冲突以它为准。
- **`docs/adr/`** — 架构决策记录(点对点消费、stdout EMIT 唯一规范通道、Workflow 指分组等)。改动触及已有 ADR 的立场时先读 ADR。
- **`docs/specs/`** — 实施 spec(如 `generic-architecture-impl.md`)。
- **`docs/plans/`** — 计划类中间成果(按需创建)。

**约定**:specs/plans/ADR 等中间成果一律放 `docs/**`;obsidian(`wiki/projects/loopflow/`)只放愿景/知识页(通用架构、Spec、PRD),不放实施文档。
