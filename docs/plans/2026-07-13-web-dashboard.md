# Web 只读看板 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 `loopflow web` 开一个只读看板，一眼看清 daemon 死活、有哪些 loop / workflow、事件流转历史，以及「一趟流程」走到哪了。

**Architecture:** 新增 `loopflow/web.py`（stdlib `http.server` + 服务端拼 HTML 字符串），零新依赖、零构建。`core.py` 加一张 KV `meta` 表（daemon 心跳 + 正在执行的 loop）和 `events.causation_id` 列（因果链）。`daemon.py` 每轮写心跳、跑 agent 前后打 running 标记、下游 emit 带 causation_id。看板纯读，写操作仍走 CLI。

**Tech Stack:** Python ≥ 3.11 标准库（`http.server` / `sqlite3` / `subprocess` / `html`）、pytest。**不引入任何新依赖。**

设计依据：[`docs/specs/2026-07-13-web-dashboard-design.md`](../specs/2026-07-13-web-dashboard-design.md)。视觉稿：Paper 文件 `Loopflow WebUI`。

## Global Constraints

- Python ≥ 3.11（`tomllib`）。**不新增运行时依赖**——`web.py` 只用标准库。
- 单向依赖 `mcp/cli/daemon/web → core`。**所有数据行为写在 `core.py`**，上层是薄壳。
- 概念权威：`CONTEXT.md` + `docs/adr/0001-0003`。**Workflow 是分组不是运行实体（无状态）；Run 不是实体（记录寄存在事件行上）；一趟流程由因果链根事件标识。** 页面上不得自创第三个列表。
- 看板**纯只读**：不实现 ack / replay / emit / 增删 loop。
- HTTP server 只绑 `127.0.0.1`（故无需认证）。
- 测试用 `tests/conftest.py` 的 `db` fixture（tmp_path 建库），注入假 `run=` / 假 `probe=`，**不真起 subprocess、不真监听端口**。
- 每个 Task 结束跑 `./scripts/regression.sh`（装依赖 + 全量 pytest）。
- 分支：`feat/web-dashboard`（已存在，spec 的 3 个 commit 在上面）。

## File Structure

| 文件 | 职责 |
|---|---|
| `loopflow/core.py`（改） | 唯一状态源。加 `meta` 表 + `causation_id` 列 + KV 读写 + 心跳/running + `event_chain()` |
| `loopflow/daemon.py`（改） | `poll_once` 写心跳、打 running 标记、下游 emit 传 `causation_id` |
| `loopflow/web.py`（新，约 170 行） | 只读看板。`probe_process()` / `health()` / `render_page()` / `Handler` / `serve()` |
| `loopflow/cli.py`（改） | 加 `web` 子命令 |
| `tests/test_core.py`（改） | meta / 心跳 / running / causation_id / event_chain |
| `tests/test_daemon.py`（改） | poll_once 写心跳、清 running、下游带 causation_id |
| `tests/test_web.py`（新） | `health()` 四态、`probe_process()` 解析、`render_page()` 内容 |
| `tests/test_cli.py`（改） | `loopflow web` 接线 |

**关键设计**：`render_page(conn, now, probe)` 是**纯函数**——喂一个 conn 出一个 HTML 字符串。测试直接调它，不用起 HTTP server。`Handler` 只是 6 行薄壳。

---

## Task 1: core —— meta 表、causation_id 列、因果链查询

**Files:**
- Modify: `loopflow/core.py`（`SCHEMA` 常量、`init_schema`、`emit_event`；新增 `set_meta` / `get_meta` / `beat` / `set_running` / `event_chain`）
- Test: `tests/test_core.py`

**Interfaces:**
- Consumes: 现有 `core.connect` / `core.emit_event` / `core._now_iso`
- Produces:
  - `core.set_meta(conn, key: str, value: str | None) -> None`（`value=None` 即删除该键）
  - `core.get_meta(conn, key: str) -> str | None`
  - `core.beat(conn, now: datetime | None = None) -> None`（写 `last_poll_at`）
  - `core.set_running(conn, loop_id: str | None, now: datetime | None = None) -> None`（`None` 即清空 `running_loop` + `running_since`）
  - `core.emit_event(conn, type, payload=None, dedup_key=None, causation_id=None) -> int | None`（**新增第 4 个关键字参数**）
  - `core.event_chain(conn, event_id: int) -> list[sqlite3.Row]`（该事件所属那一趟流程的全部事件，按根事件下探，id 升序）

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_core.py` 末尾：

```python
def test_meta_kv_set_get_delete(db):
    assert core.get_meta(db, "nope") is None
    core.set_meta(db, "k", "v1")
    assert core.get_meta(db, "k") == "v1"
    core.set_meta(db, "k", "v2")          # upsert 覆盖
    assert core.get_meta(db, "k") == "v2"
    core.set_meta(db, "k", None)          # None = 删除
    assert core.get_meta(db, "k") is None


def test_beat_and_set_running(db):
    from datetime import datetime
    core.beat(db, now=datetime(2026, 7, 13, 10, 0, 0))
    assert core.get_meta(db, "last_poll_at") == "2026-07-13T10:00:00"

    core.set_running(db, "triage", now=datetime(2026, 7, 13, 10, 0, 5))
    assert core.get_meta(db, "running_loop") == "triage"
    assert core.get_meta(db, "running_since") == "2026-07-13T10:00:05"

    core.set_running(db, None)            # 清空两个键
    assert core.get_meta(db, "running_loop") is None
    assert core.get_meta(db, "running_since") is None


def test_emit_event_records_causation_id(db):
    root = core.emit_event(db, "kick")
    child = core.emit_event(db, "downstream", payload="p", causation_id=root)
    rows = {r["id"]: r for r in core.list_events(db)}
    assert rows[root]["causation_id"] is None      # 根事件
    assert rows[child]["causation_id"] == root


def test_event_chain_walks_root_to_leaves(db):
    a = core.emit_event(db, "__cron__triage")                 # 根
    b = core.emit_event(db, "confirm-ready", causation_id=a)
    c = core.emit_event(db, "impl-ready", causation_id=b)
    other = core.emit_event(db, "unrelated")                  # 另一趟,不该混进来

    # 从链条中间任一节点问,都得到同一条完整的链
    for probe in (a, b, c):
        chain = [r["id"] for r in core.event_chain(db, probe)]
        assert chain == [a, b, c], f"从 #{probe} 问链,得到 {chain}"

    assert [r["id"] for r in core.event_chain(db, other)] == [other]


def test_event_chain_includes_fanout_siblings(db):
    root = core.emit_event(db, "__cron__triage")
    x = core.emit_event(db, "a-ready", causation_id=root)
    y = core.emit_event(db, "b-ready", causation_id=root)     # 同一次 run EMIT 两条
    assert [r["id"] for r in core.event_chain(db, y)] == [root, x, y]
```

- [ ] **Step 2: 跑测试确认失败**

```bash
python3.11 -m pytest tests/test_core.py -k "meta or beat or causation or chain" -v
```

Expected: FAIL —— `AttributeError: module 'loopflow.core' has no attribute 'get_meta'`

- [ ] **Step 3: 改 SCHEMA + init_schema（幂等迁移）**

`loopflow/core.py`，`events` 表建表语句末尾加一列，并在 `SCHEMA` 追加 `meta` 表：

```python
CREATE TABLE IF NOT EXISTS events (
  id             INTEGER PRIMARY KEY,
  type           TEXT NOT NULL,
  payload        TEXT,
  status         TEXT NOT NULL DEFAULT 'pending',
  attempts       INTEGER NOT NULL DEFAULT 0,
  acked          INTEGER NOT NULL DEFAULT 0,
  loop_id        TEXT,
  created_at     TEXT NOT NULL,
  dedup_key      TEXT UNIQUE,
  exit_code      INTEGER,
  output_summary TEXT,
  causation_id   INTEGER
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
```

**注意**：`CREATE TABLE IF NOT EXISTS` 对**已存在的库不会加列**——存量库（比如用户的 `~/.loopflow/loopflow.db`）必须显式 ALTER。改 `init_schema`：

```python
def init_schema(conn):
    conn.executescript(SCHEMA)
    # 存量库补列(新库已在 SCHEMA 里建好,这里会抛 duplicate column name,吞掉即幂等)
    try:
        conn.execute("ALTER TABLE events ADD COLUMN causation_id INTEGER")
    except sqlite3.OperationalError:
        pass
    conn.commit()
```

- [ ] **Step 4: 加 meta KV + 心跳 + running**

`loopflow/core.py`，放在 `emit_event` 之前：

```python
def set_meta(conn, key, value):
    if value is None:
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
    else:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    conn.commit()


def get_meta(conn, key):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def beat(conn, now=None):
    """daemon 每轮轮询打一次心跳 —— 看板据此判断轮询循环是否还在转。"""
    set_meta(conn, "last_poll_at", (now or datetime.now()).isoformat(timespec="seconds"))


def set_running(conn, loop_id, now=None):
    """标记正在执行的 loop。exec_agent 是同步阻塞的,长跑 agent 期间心跳必然陈旧;
    有这个标记,看板才能把「正在跑 agent」和「轮询卡死」区分开。loop_id=None 即清空。"""
    if loop_id is None:
        set_meta(conn, "running_loop", None)
        set_meta(conn, "running_since", None)
    else:
        set_meta(conn, "running_loop", loop_id)
        set_meta(conn, "running_since",
                 (now or datetime.now()).isoformat(timespec="seconds"))
```

- [ ] **Step 5: `emit_event` 增 causation_id 参数**

替换 `loopflow/core.py` 现有的 `emit_event`：

```python
def emit_event(conn, type, payload=None, dedup_key=None, causation_id=None):
    try:
        cur = conn.execute(
            "INSERT INTO events (type, payload, status, attempts, created_at, "
            "dedup_key, causation_id) VALUES (?, ?, 'pending', 0, ?, ?, ?)",
            (type, payload, _now_iso(), dedup_key, causation_id))
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        conn.rollback()
        return None
```

`causation_id IS NULL` 即一趟流程的**根事件**（cron 投递 / `loopflow emit` / MCP `emit_event` 都是根）——这就是 ADR-0003 说的流程实例身份。

- [ ] **Step 6: 加 `event_chain`**

`loopflow/core.py`，放在 `query_history` 之后：

```python
def event_chain(conn, event_id):
    """该事件所属那一趟流程的全部事件:先顺 causation_id 上溯到根,再从根下探。

    ADR-0003:「一趟流程」不设实体,由因果链的根事件标识。
    """
    root, seen = event_id, {event_id}
    while True:
        r = conn.execute("SELECT causation_id FROM events WHERE id=?",
                         (root,)).fetchone()
        if r is None or r["causation_id"] is None or r["causation_id"] in seen:
            break                       # seen 兜环:pipeline 成环时不至于死循环
        root = r["causation_id"]
        seen.add(root)

    chain, queue = [], [root]
    while queue:
        row = conn.execute("SELECT * FROM events WHERE id=?",
                           (queue.pop(0),)).fetchone()
        if row is None:
            continue
        chain.append(row)
        queue += [c["id"] for c in conn.execute(
            "SELECT id FROM events WHERE causation_id=? ORDER BY id",
            (row["id"],)).fetchall()]
    return sorted(chain, key=lambda r: r["id"])
```

- [ ] **Step 7: 跑测试确认通过**

```bash
python3.11 -m pytest tests/test_core.py -v
```

Expected: 全部 PASS（含既有测试——`emit_event` 新增的是**关键字参数且有默认值**，旧调用不受影响）

- [ ] **Step 8: 验证存量库迁移不炸**

拿用户的真库跑一次（只读 schema 检查，不改数据）：

```bash
python3.11 -c "
from loopflow import core
conn = core.connect(core.db_path())
cols = [r[1] for r in conn.execute('PRAGMA table_info(events)')]
print('causation_id' in cols and 'meta' or 'FAIL')
print([r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")])
"
```

Expected: 打印 `meta`，表列表含 `loops` / `workflows` / `events` / `meta`。**再跑一次同样命令**，确认幂等（不抛 `duplicate column name`）。

- [ ] **Step 9: 跑全量回归**

```bash
./scripts/regression.sh
```

Expected: 全绿

- [ ] **Step 10: 提交**

```bash
git add loopflow/core.py tests/test_core.py
git commit -m "feat(core): meta KV 表(心跳/running) + events.causation_id + event_chain

- init_schema 幂等 ALTER 补列(CREATE TABLE IF NOT EXISTS 不会给存量库加列)
- causation_id IS NULL 即一趟流程的根事件(ADR-0003 的流程实例身份)
- event_chain 从任一节点上溯到根再下探,兜环"
```

---

## Task 2: daemon —— 写心跳、打 running 标记、下游 emit 带 causation_id

**Files:**
- Modify: `loopflow/daemon.py:31-75`（`poll_once`）
- Test: `tests/test_daemon.py`

**Interfaces:**
- Consumes: Task 1 的 `core.beat` / `core.set_running` / `core.emit_event(..., causation_id=)`
- Produces: 无新函数——只改 `poll_once` 行为。下游事件行的 `causation_id` = 触发它的那条事件的 id。

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_daemon.py` 末尾：

```python
def test_poll_once_writes_heartbeat(db):
    from datetime import datetime
    daemon.poll_once(db, {}, now=datetime(2026, 7, 13, 10, 0, 0))
    assert core.get_meta(db, "last_poll_at") == "2026-07-13T10:00:00"


def test_poll_once_sets_downstream_causation_id(db):
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    root = core.emit_event(db, "kick")
    daemon.poll_once(db, {"fake": "x {prompt}"},
                     run=lambda *a: (0, "EMIT confirm-ready issue-482\n"))

    child = [e for e in core.list_events(db) if e["type"] == "confirm-ready"][0]
    assert child["causation_id"] == root
    assert [r["id"] for r in core.event_chain(db, child["id"])] == [root, child["id"]]


def test_poll_once_clears_running_after_agent(db):
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    core.emit_event(db, "kick")

    seen = {}

    def spy_run(template, prompt, workdir, timeout):
        # agent 执行期间,running 标记必须是立着的
        seen["during"] = core.get_meta(db, "running_loop")
        return 0, ""

    daemon.poll_once(db, {"fake": "x {prompt}"}, run=spy_run)

    assert seen["during"] == "triage"                     # 跑的时候立着
    assert core.get_meta(db, "running_loop") is None      # 跑完清掉
    assert core.get_meta(db, "running_since") is None


def test_poll_once_clears_running_when_agent_raises(db):
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    core.emit_event(db, "kick")

    def boom(*a):
        raise RuntimeError("agent 炸了")

    with pytest.raises(RuntimeError):
        daemon.poll_once(db, {"fake": "x {prompt}"}, run=boom)

    # 崩了也得清 —— 否则看板永远显示「正在执行 triage」
    assert core.get_meta(db, "running_loop") is None


def test_journal_hit_replay_also_sets_causation_id(db):
    """journal 命中(崩溃恢复)补发的下游,一样要带 causation_id。"""
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    root = core.emit_event(db, "kick")
    # 模拟:已 record_run 成功但没来得及 mark done 就崩了
    core.record_run(db, root, "triage", 0, "EMIT confirm-ready issue-482")

    calls = []
    daemon.poll_once(db, {"fake": "x {prompt}"},
                     run=lambda *a: calls.append(1) or (0, ""))

    assert calls == []                                    # 不重跑 agent
    child = [e for e in core.list_events(db) if e["type"] == "confirm-ready"][0]
    assert child["causation_id"] == root
```

确认 `tests/test_daemon.py` 顶部已 `import pytest`；若无则加。

- [ ] **Step 2: 跑测试确认失败**

```bash
python3.11 -m pytest tests/test_daemon.py -k "heartbeat or causation or running or journal_hit_replay" -v
```

Expected: FAIL —— `last_poll_at` 为 `None`、`causation_id` 为 `None`

- [ ] **Step 3: 改 `poll_once`**

`loopflow/daemon.py`，整个替换 `poll_once`：

```python
def poll_once(conn, agents, now=None, run=exec_agent):
    now = now or datetime.now()
    core.beat(conn, now)          # 心跳:看板据此判断轮询循环还在不在转

    # 1) cron 到点 → 投递 __cron__ 事件(dedup_key 保证每分钟至多一条)
    #    cron 事件是根事件(causation_id 留空)——它是一趟流程的起点
    for loop in core.list_loops(conn):
        if loop["trigger_type"] == "cron" and core.cron_due(loop["trigger_value"], now):
            core.emit_event(conn, f"__cron__{loop['id']}",
                            dedup_key=f"{loop['id']}:{now:%Y-%m-%dT%H:%M}")

    # 2) 处理 pending 事件(快照;本轮新 emit 的下轮再处理)
    for ev in core.list_events(conn, status="pending"):
        # journal 命中:既往已成功执行(崩溃在 mark 前) → 补发下游 + 标 done,不重跑 agent。
        # 置于拓扑匹配之前:已完成的 run 收尾与当前 loop 是否存在/gated 无关。
        if ev["exit_code"] == 0 and ev["loop_id"]:
            for i, (etype, payload) in enumerate(core.parse_emits(ev["output_summary"])):
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}",
                                causation_id=ev["id"])
            core.mark(conn, ev["id"], "done")
            continue
        loop = _match_loop(conn, ev)
        if loop is None:
            core.mark(conn, ev["id"], "done")
            continue
        if ev["attempts"] >= core.MAX_ATTEMPTS:
            core.mark(conn, ev["id"], "dead")           # F8 毒丸逃生舱
            continue
        if loop["gate"] and not ev["acked"]:
            core.mark(conn, ev["id"], "waiting_human")  # F9 人机 gate
            continue
        template = agents.get(loop["agent"])
        if template is None:
            core.record_run(conn, ev["id"], loop["id"], 127,
                            f"unknown agent: {loop['agent']}")
            core.mark(conn, ev["id"], "dead")
            continue
        prompt = core.render_prompt(loop["prompt"], ev["type"], ev["payload"])
        core.set_running(conn, loop["id"])
        try:
            code, out = run(template, prompt, loop["workdir"], loop["timeout"])
        finally:
            core.set_running(conn, None)   # agent 抛异常也要清,否则看板永远「正在执行」
        core.record_run(conn, ev["id"], loop["id"], code, core.grep_emit(out))
        if code == 0:
            for i, (etype, payload) in enumerate(core.parse_emits(out)):  # F5 事件流转
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}",
                                causation_id=ev["id"])
            core.mark(conn, ev["id"], "done")
        else:
            core.bump_attempts(conn, ev["id"])              # 下轮重试直到 MAX
```

- [ ] **Step 4: 跑测试确认通过**

```bash
python3.11 -m pytest tests/test_daemon.py -v
```

Expected: 全部 PASS（含既有的 journal / gate / 死信测试）

- [ ] **Step 5: 跑全量回归**

```bash
./scripts/regression.sh
```

Expected: 全绿

- [ ] **Step 6: 提交**

```bash
git add loopflow/daemon.py tests/test_daemon.py
git commit -m "feat(daemon): 每轮写心跳 + agent 执行期打 running 标记 + 下游 emit 带 causation_id

- set_running 用 try/finally 兜住,agent 抛异常也清标记
- journal 命中补发的下游同样带 causation_id
- cron 事件不带 causation_id —— 它是一趟流程的根"
```

---

## Task 3: web —— 进程探测与健康判定

**Files:**
- Create: `loopflow/web.py`
- Test: `tests/test_web.py`（新建）

**Interfaces:**
- Consumes: Task 1 的 `core.get_meta`、`core.POLL_INTERVAL`
- Produces:
  - `web.probe_process() -> tuple[int | None, bool | None]` —— 返回 `(pid, launchd_loaded)`。非 macOS 时 `launchd_loaded` 为 `None`
  - `web.health(conn, now=None, probe=None) -> dict` —— 键：`state`（`ok` / `busy` / `stalled` / `down`）、`label`、`beat_ago`、`pid`、`launchd`、`running`、`running_ago`
  - `web.STALE_FACTOR = 3` —— 心跳超过 `POLL_INTERVAL × 3` 秒未更新即判定陈旧

**健康判定的四态**（顺序不可换）：

| 条件 | state | 页面文案 | 含义 |
|---|---|---|---|
| 心跳陈旧 **且** 无进程 | `down` | 未运行 | daemon 没了 |
| 有 `running_loop` | `busy` | 正在执行 `<loop>` | 长跑 agent 阻塞轮询——**不是故障** |
| 心跳新鲜 | `ok` | 运行中 | 正常空转 |
| 其余（心跳陈旧但进程还在） | `stalled` | 轮询停摆 | 进程活着但循环卡死 |

`down` 必须排第一：若 daemon 在跑 agent 时崩掉，`running_loop` 会留在库里，只看它会误报 `busy`。

- [ ] **Step 1: 写失败测试**

新建 `tests/test_web.py`：

```python
from datetime import datetime, timedelta

from loopflow import core, web


def _probe(pid=4821, launchd=True):
    return lambda: (pid, launchd)


def test_health_ok_when_heartbeat_fresh(db):
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.beat(db, now=now - timedelta(seconds=3))
    h = web.health(db, now=now, probe=_probe())
    assert h["state"] == "ok"
    assert h["label"] == "运行中"
    assert h["pid"] == 4821


def test_health_busy_when_agent_running(db):
    now = datetime(2026, 7, 13, 10, 0, 0)
    # 长跑 agent:心跳早陈旧了(阻塞在 subprocess 上),但这不是故障
    core.beat(db, now=now - timedelta(minutes=6))
    core.set_running(db, "triage", now=now - timedelta(minutes=6))
    h = web.health(db, now=now, probe=_probe())
    assert h["state"] == "busy"
    assert "triage" in h["label"]
    assert h["running"] == "triage"


def test_health_stalled_when_heartbeat_stale_but_process_alive(db):
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.beat(db, now=now - timedelta(minutes=4))   # 远超 POLL_INTERVAL*3
    h = web.health(db, now=now, probe=_probe())
    assert h["state"] == "stalled"
    assert h["label"] == "轮询停摆"


def test_health_down_when_no_heartbeat_and_no_process(db):
    h = web.health(db, now=datetime(2026, 7, 13, 10, 0, 0),
                   probe=_probe(pid=None, launchd=False))
    assert h["state"] == "down"
    assert h["label"] == "未运行"


def test_health_down_beats_stale_running_marker(db):
    """daemon 跑 agent 时崩了 → running 标记留在库里。不能误报 busy。"""
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.beat(db, now=now - timedelta(minutes=6))
    core.set_running(db, "triage", now=now - timedelta(minutes=6))
    h = web.health(db, now=now, probe=_probe(pid=None, launchd=False))
    assert h["state"] == "down"


def test_probe_process_parses_pgrep_output(monkeypatch):
    import subprocess

    class R:
        returncode = 0
        stdout = "4821\n"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    monkeypatch.setattr(web.sys, "platform", "linux")   # 跳过 launchctl 分支
    pid, launchd = web.probe_process()
    assert pid == 4821
    assert launchd is None                              # 非 macOS 无 launchd 概念


def test_probe_process_survives_missing_pgrep(monkeypatch):
    import subprocess

    def boom(*a, **k):
        raise FileNotFoundError("pgrep 不存在")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(web.sys, "platform", "linux")
    assert web.probe_process() == (None, None)          # 探测失败不炸,降级
```

- [ ] **Step 2: 跑测试确认失败**

```bash
python3.11 -m pytest tests/test_web.py -v
```

Expected: FAIL —— `ModuleNotFoundError: No module named 'loopflow.web'`

- [ ] **Step 3: 建 `loopflow/web.py`，写探测与健康判定**

```python
"""只读看板:一眼看清 daemon 死活、有哪些 loop/workflow、事件流转到哪了。

纯只读 —— ack / replay / emit / 增删 loop 仍走 CLI。
零新依赖:stdlib http.server + 服务端拼 HTML。
"""
import html
import subprocess
import sys
import webbrowser
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from loopflow import core

STALE_FACTOR = 3          # 心跳超过 POLL_INTERVAL × 3 秒未更新 = 轮询陈旧


def probe_process():
    """(pid, launchd_loaded)。探测失败一律降级返回 None,不让看板崩。"""
    pid = None
    try:
        r = subprocess.run(["pgrep", "-f", "loopflow.*run"],
                           capture_output=True, text=True, timeout=2)
        pids = [int(x) for x in r.stdout.split() if x.isdigit()]
        pid = pids[0] if pids else None
    except (OSError, subprocess.SubprocessError, ValueError):
        pid = None

    if sys.platform != "darwin":
        return pid, None
    try:
        r = subprocess.run(["launchctl", "list", "com.loopflow.daemon"],
                           capture_output=True, timeout=2)
        return pid, r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return pid, None


def _ago(iso, now):
    if not iso:
        return None
    s = int((now - datetime.fromisoformat(iso)).total_seconds())
    if s < 60:
        return f"{s} 秒前"
    if s < 3600:
        return f"{s // 60} 分 {s % 60} 秒前"
    return f"{s // 3600} 小时 {s % 3600 // 60} 分前"


def health(conn, now=None, probe=None):
    now = now or datetime.now()
    probe = probe or probe_process
    beat = core.get_meta(conn, "last_poll_at")
    running = core.get_meta(conn, "running_loop")
    since = core.get_meta(conn, "running_since")
    pid, launchd = probe()

    fresh = bool(beat) and (
        (now - datetime.fromisoformat(beat)).total_seconds()
        < core.POLL_INTERVAL * STALE_FACTOR)

    # 顺序不可换:daemon 跑 agent 时崩掉会把 running 标记留在库里,
    # 只看 running 会误报 busy —— 所以「没进程且心跳陈旧」必须先判。
    if not fresh and not pid:
        state, label = "down", "未运行"
    elif running:
        state, label = "busy", f"正在执行 {running}"
    elif fresh:
        state, label = "ok", "运行中"
    else:
        state, label = "stalled", "轮询停摆"

    return {"state": state, "label": label,
            "beat": beat, "beat_ago": _ago(beat, now),
            "pid": pid, "launchd": launchd,
            "running": running, "running_ago": _ago(since, now)}
```

- [ ] **Step 4: 跑测试确认通过**

```bash
python3.11 -m pytest tests/test_web.py -v
```

Expected: 7 passed

- [ ] **Step 5: 提交**

```bash
git add loopflow/web.py tests/test_web.py
git commit -m "feat(web): 进程探测 + 四态健康判定(ok/busy/stalled/down)

- busy 态把「长跑 agent 阻塞轮询」和「轮询卡死」分开,避免误报
- down 优先于 busy:daemon 跑 agent 时崩掉会留下陈旧 running 标记
- 探测失败降级返回 None,不让看板崩"
```

---

## Task 4: web —— 两栏页面渲染

**Files:**
- Modify: `loopflow/web.py`（新增 `CSS` / `render_page` 及若干 `_`-前缀渲染辅助）
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: Task 3 的 `health()`；Task 1 的 `core.event_chain`；现有 `core.list_loops` / `core.list_workflows` / `core.status` / `core.query_history`
- Produces: `web.render_page(conn, now=None, probe=None) -> str` —— **纯函数**，喂 conn 出完整 HTML 字符串。测试直接调它，不起 HTTP server。

**页面结构**（依 spec §4，Paper 画板 `Dashboard — 健康态`）：

- Header：`loopflow` wordmark + DB 路径 + 「每 5 秒自动刷新」
- 左栏（380px）：daemon 状态 → 四个事件计数 → workflow/loop 树
- 右栏：最近 50 条事件，每行 `<details>` 展开显示消费 loop、payload、EMIT 输出、**这一趟的因果链**
- 自动刷新：一小段 JS 每 5s `location.reload()`，**有任何 `<details>` 展开时暂停**

**所有用户数据必须 `html.escape()`** —— payload / prompt / EMIT 输出都是 agent 吐出来的自由文本，直接插进 HTML 会破页面。

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_web.py`：

```python
def test_render_page_shows_loops_workflows_and_counts(db):
    core.create_workflow(db, "pipe", "分诊线")
    core.register_loop(db, "triage", "cron:0 */6 * * *", "claude", "扫 issue",
                       workflow_id="pipe")
    core.register_loop(db, "confirm", "event:confirm-ready", "claude", "确认",
                       gate=True, workflow_id="pipe")
    core.emit_event(db, "kick")

    page = web.render_page(db, now=datetime(2026, 7, 13, 10, 0, 0),
                           probe=_probe(pid=None, launchd=False))

    assert "triage" in page
    assert "confirm" in page
    assert "0 */6 * * *" in page          # cron 表达式原样可读
    assert "分诊线" in page                # workflow 名
    assert "GATE" in page                 # gate 标记
    assert "未运行" in page                # daemon 状态
    assert "pending" in page


def test_render_page_shows_causal_chain_in_expanded_row(db):
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    root = core.emit_event(db, "kick")
    child = core.emit_event(db, "confirm-ready", payload="issue-482",
                            causation_id=root)

    page = web.render_page(db, probe=_probe())

    # 一趟流程:两条事件的 id 应当出现在同一条链上
    assert f"#{root}" in page
    assert f"#{child}" in page
    assert "issue-482" in page


def test_render_page_escapes_agent_output(db):
    """payload / EMIT 输出是 agent 吐的自由文本 —— 不转义会破页面。"""
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    eid = core.emit_event(db, "kick", payload="<script>alert(1)</script>")
    core.record_run(db, eid, "triage", 0, "EMIT x <img src=x onerror=alert(1)>")

    page = web.render_page(db, probe=_probe())

    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert "onerror=alert(1)>" not in page


def test_render_page_empty_db_does_not_crash(db):
    page = web.render_page(db, probe=_probe(pid=None, launchd=False))
    assert "loopflow" in page
    assert "还没有 loop" in page          # 空态有话说,不是一片空白
```

- [ ] **Step 2: 跑测试确认失败**

```bash
python3.11 -m pytest tests/test_web.py -k render -v
```

Expected: FAIL —— `AttributeError: module 'loopflow.web' has no attribute 'render_page'`

- [ ] **Step 3: 加 CSS 常量**

追加到 `loopflow/web.py`（色值取自 spec §4.1 / Paper 画板，maritime 配色）：

```python
CSS = """
:root{
  --bg:#EEF1F3; --surface:#FFFFFF; --ink:#0B1B2B; --muted:#6B7C8C;
  --line:#D3DAE0; --row:#E7EBEE; --accent:#1B4F8A;
  --ok:#0F8A5F; --dead:#C2382F; --wait:#C78A16;
  --ui:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font:400 13px/1.5 var(--ui)}
code,.mono{font-family:var(--mono)}
header{display:flex;align-items:baseline;justify-content:space-between;
  padding:28px 32px 20px;border-bottom:1px solid var(--line)}
header h1{font-size:28px;font-weight:600;letter-spacing:-.02em}
.sub{font-family:var(--mono);font-size:12px;color:var(--muted)}
.body{display:flex;align-items:stretch;min-height:calc(100vh - 90px)}
.left{width:380px;flex-shrink:0;padding:24px 28px 24px 32px;
  border-right:1px solid var(--line);display:flex;flex-direction:column;gap:28px}
.right{flex:1;padding:24px 32px 24px 28px;display:flex;flex-direction:column;gap:14px}
.lbl{font-size:11px;font-weight:600;letter-spacing:.1em;color:var(--muted)}
.state{display:flex;align-items:center;gap:10px;margin:14px 0}
.state b{font-size:22px;font-weight:600;letter-spacing:-.01em}
.dot{width:9px;height:9px;border-radius:99px;flex-shrink:0}
.dot.sm{width:7px;height:7px}
.ok{background:var(--ok)} .dead{background:var(--dead)}
.wait{background:var(--wait)} .idle{background:var(--line)} .busy{background:var(--accent)}
.t-ok{color:var(--ok)} .t-dead{color:var(--dead)}
.t-wait{color:#8A5F0A} .t-busy{color:var(--accent)} .t-muted{color:var(--muted)}
.kv{display:flex;gap:12px;align-items:baseline;margin-bottom:7px}
.kv span:first-child{width:56px;flex-shrink:0;font-size:12px;color:var(--muted)}
.counts{display:flex}
.counts div{flex:1}
.counts b{display:block;font-family:var(--mono);font-size:22px;font-weight:500}
.counts span{font-size:11px;font-weight:500;color:var(--muted)}
.wf{margin-bottom:20px}
.wf>h3{font-size:13px;font-weight:600;color:var(--accent);display:inline}
.wf>.n{font-size:12px;color:var(--muted);margin-left:8px}
.loops{border-left:2px solid var(--line);padding-left:12px;margin-top:10px}
.loop{display:flex;gap:9px;margin-bottom:12px}
.loop .dot{margin-top:5px}
.loop .b{flex:1}
.loop .r1{display:flex;justify-content:space-between;align-items:baseline}
.loop .id{font-family:var(--mono);font-size:13px;font-weight:500}
.loop .ag{font-size:11px;color:var(--muted)}
.loop .tr{font-family:var(--mono);font-size:11px;color:var(--muted);margin-top:3px}
.gate{padding:1px 5px;margin-left:7px;border-radius:3px;background:#F6EAD2;
  font-size:10px;font-weight:600;letter-spacing:.04em;color:#8A5F0A}
table{width:100%;border-collapse:collapse}
th{text-align:left;font-size:11px;font-weight:500;color:var(--muted);
  padding:0 8px 8px;border-bottom:1px solid var(--line)}
th.r,td.r{text-align:right}
tbody tr{border-bottom:1px solid var(--row)}
tr.s-dead{background:#FCF1F0}
tr.s-waiting_human{background:#FDF8EE}
td{padding:11px 8px;vertical-align:middle}
td.id,td.exit,td.t{font-family:var(--mono);font-size:12px;color:var(--muted)}
td.ty{font-family:var(--mono);font-size:13px;font-weight:500}
td.pl{font-family:var(--mono);font-size:12px;color:var(--muted)}
td.st{font-size:12px;font-weight:500}
summary{cursor:pointer;list-style:none;font-size:11px;color:var(--accent)}
summary::-webkit-details-marker{display:none}
.detail{padding:2px 8px 16px 71px;background:var(--surface)}
.detail .kv span:first-child{width:64px;font-size:11px;font-weight:500}
.emit{padding:10px 12px;background:#F3F6F8;border-left:2px solid var(--accent);
  border-radius:0 4px 4px 0;font-family:var(--mono);font-size:12px;white-space:pre-wrap}
.chip{padding:2px 7px;border-radius:4px;background:#EDF1F5;
  font-family:var(--mono);font-size:12px}
.chip.me{background:var(--accent);color:#fff;font-weight:500}
.empty{color:var(--muted);font-size:12px;padding:16px 8px}
"""
```

- [ ] **Step 4: 加自动刷新 JS**

追加到 `loopflow/web.py`：

```python
# 展开着 <details> 时暂停刷新 —— 否则你正读 EMIT 输出,5 秒后它自己收起来了
JS = """
setInterval(() => {
  if (!document.querySelector('details[open]')) location.reload();
}, 5000);
"""
```

- [ ] **Step 5: 写 `render_page`**

追加到 `loopflow/web.py`：

```python
def _e(v):
    """转义 —— payload / EMIT 输出都是 agent 吐的自由文本,直接插会破页面。"""
    return html.escape(str(v)) if v is not None else ""


_DOT = {"done": "ok", "dead": "dead", "waiting_human": "wait", "pending": "idle"}
_ST_TEXT = {"done": ("done", "t-ok"), "dead": ("dead", "t-dead"),
            "waiting_human": ("等待 ack", "t-wait"), "pending": ("pending", "t-muted")}


def _render_health(h):
    rows = [("心跳", h["beat_ago"] or "无记录", "t-dead" if h["state"] in
             ("stalled", "down") else ""),
            ("进程", f"PID {h['pid']}" if h["pid"] else "未找到",
             "" if h["pid"] else "t-dead")]
    if h["launchd"] is not None:
        rows.append(("launchd", "已加载" if h["launchd"] else "未加载",
                     "" if h["launchd"] else "t-dead"))
    if h["running"]:
        rows.insert(0, ("已执行", h["running_ago"] or "—", "t-busy"))

    kv = "".join(
        f'<div class="kv"><span>{_e(k)}</span>'
        f'<span class="mono {cls}">{_e(v)}</span></div>'
        for k, v, cls in rows)
    tone = {"ok": "ok", "busy": "busy", "stalled": "dead", "down": "dead"}[h["state"]]
    return (f'<div class="lbl">DAEMON</div>'
            f'<div class="state"><i class="dot {tone}"></i>'
            f'<b class="t-{tone}">{_e(h["label"])}</b></div>{kv}')


def _render_counts(st):
    cells = ""
    for k in ("pending", "done", "dead", "waiting_human"):
        n = st[k]
        cls = ""
        if k == "dead" and n:
            cls = "t-dead"
        elif k == "waiting_human" and n:
            cls = "t-wait"
        elif not n:
            cls = "t-muted"
        label = "waiting" if k == "waiting_human" else k
        cells += (f'<div><b class="{cls}">{n}</b>'
                  f'<span class="{cls}">{label}</span></div>')
    return f'<div class="lbl">事件</div><div class="counts">{cells}</div>'


def _render_loop(conn, loop):
    last = conn.execute(
        "SELECT exit_code FROM events WHERE loop_id=? ORDER BY id DESC LIMIT 1",
        (loop["id"],)).fetchone()
    if last is None:
        tone = "idle"                       # 还没跑过
    else:
        tone = "ok" if last["exit_code"] == 0 else "dead"
    trigger = ("cron " + loop["trigger_value"] if loop["trigger_type"] == "cron"
               else "event:" + loop["trigger_value"])
    gate = '<span class="gate">GATE</span>' if loop["gate"] else ""
    return (f'<div class="loop"><i class="dot sm {tone}"></i><div class="b">'
            f'<div class="r1"><div><span class="id">{_e(loop["id"])}</span>{gate}</div>'
            f'<span class="ag">{_e(loop["agent"])}</span></div>'
            f'<div class="tr">{_e(trigger)}</div></div></div>')


def _render_topology(conn):
    loops = core.list_loops(conn)
    if not loops:
        return ('<div class="lbl">WORKFLOW · LOOP</div>'
                '<div class="empty">还没有 loop —— '
                '<code>loopflow loop add ...</code></div>')

    groups = {}                             # workflow_id(None=未分组) → [loop]
    for l in loops:
        groups.setdefault(l["workflow_id"], []).append(l)
    names = {w["id"]: w["name"] for w in core.list_workflows(conn)}

    out = '<div class="lbl">WORKFLOW · LOOP</div>'
    for wf_id, ls in sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0])):
        # Workflow 是分组不是运行实体(ADR-0003) —— 故此处只有名字,没有状态
        if wf_id is None:
            head = '<h3 class="t-muted">未分组</h3>'
        else:
            head = f'<h3>{_e(wf_id)}</h3>'
            if names.get(wf_id):
                head += f'<span class="n">{_e(names[wf_id])}</span>'
        rows = "".join(_render_loop(conn, l) for l in ls)
        out += (f'<div class="wf">{head}<span class="n">{len(ls)} loops</span>'
                f'<div class="loops">{rows}</div></div>')
    return out


def _render_chain(conn, ev):
    chain = core.event_chain(conn, ev["id"])
    if len(chain) < 2:
        return ('<div class="kv"><span>这一趟</span>'
                '<span class="t-muted">只有本条 —— 没有上下游</span></div>')
    chips = ' <span class="t-muted">→</span> '.join(
        f'<span class="chip{" me" if r["id"] == ev["id"] else ""}">#{r["id"]}</span>'
        for r in chain)
    root = chain[0]["id"]
    return (f'<div class="kv"><span>这一趟</span><span>{chips}</span></div>'
            f'<div class="kv"><span>根事件</span>'
            f'<span class="mono t-muted">#{root}</span></div>')


def _render_events(conn):
    evs = core.query_history(conn, limit=50)
    if not evs:
        return ('<div class="lbl">事件流</div>'
                '<div class="empty">还没有事件 —— daemon 起来后 cron 到点会自动投递,'
                '或 <code>loopflow emit &lt;type&gt;</code> 手动注入</div>')

    rows = ""
    for ev in evs:
        st = ev["status"]
        text, cls = _ST_TEXT.get(st, (st, ""))
        if st == "dead":
            text = f"dead · {ev['attempts']}/{core.MAX_ATTEMPTS} 次"
        emit = (f'<div class="kv"><span>EMIT</span>'
                f'<div class="emit">{_e(ev["output_summary"])}</div></div>'
                if ev["output_summary"] else "")
        rows += f"""<tr class="s-{_e(st)}">
<td><i class="dot sm {_DOT.get(st, 'idle')}"></i></td>
<td class="id">{ev['id']}</td>
<td class="ty">{_e(ev['type'])}</td>
<td class="pl">{_e(ev['payload']) or '—'}</td>
<td class="st {cls}">{_e(text)}</td>
<td class="exit">{ev['exit_code'] if ev['exit_code'] is not None else '—'}</td>
<td class="t r">{_e(ev['created_at'][11:16])}</td>
</tr>
<tr><td colspan="7" style="padding:0"><details><summary style="padding:0 8px 8px 71px">
展开 payload / EMIT / 因果链</summary><div class="detail">
<div class="kv"><span>消费 loop</span><span class="mono">{_e(ev['loop_id']) or '—'}</span></div>
<div class="kv"><span>payload</span><span class="mono t-muted">{_e(ev['payload']) or '（空）'}</span></div>
{emit}{_render_chain(conn, ev)}
</div></details></td></tr>"""

    return f"""<div class="lbl">事件流</div>
<table><thead><tr><th></th><th>#</th><th>事件类型</th><th>payload</th>
<th>状态</th><th>exit</th><th class="r">时间</th></tr></thead>
<tbody>{rows}</tbody></table>"""


def render_page(conn, now=None, probe=None):
    h = health(conn, now=now, probe=probe)
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>loopflow</title><style>{CSS}</style></head><body>
<header><div><h1>loopflow</h1> <span class="sub">{_e(core.db_path())}</span></div>
<span class="sub">每 5 秒自动刷新（展开时暂停）</span></header>
<div class="body">
<div class="left">
  <div>{_render_health(h)}</div>
  <div>{_render_counts(core.status(conn))}</div>
  <div>{_render_topology(conn)}</div>
</div>
<div class="right">{_render_events(conn)}</div>
</div>
<script>{JS}</script></body></html>"""
```

- [ ] **Step 6: 跑测试确认通过**

```bash
python3.11 -m pytest tests/test_web.py -v
```

Expected: 11 passed

- [ ] **Step 7: 提交**

```bash
git add loopflow/web.py tests/test_web.py
git commit -m "feat(web): 两栏页面渲染(左拓扑/右事件流,展开显因果链)

- render_page 是纯函数,测试直接调,不起 HTTP server
- 所有 agent 产出(payload/EMIT)走 html.escape —— 自由文本会破页面
- Workflow 只渲染名字不渲染状态(ADR-0003:它是分组不是运行实体)
- 自动刷新在 <details> 展开时暂停"
```

---

## Task 5: CLI —— `loopflow web` 子命令

**Files:**
- Modify: `loopflow/web.py`（新增 `Handler` / `serve`）
- Modify: `loopflow/cli.py`（`cmd_web` + parser）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 4 的 `render_page`
- Produces:
  - `web.serve(port: int = 8787, open_browser: bool = True) -> None` —— 阻塞;只绑 `127.0.0.1`
  - `cli.cmd_web(args)` —— `args.port` / `args.no_open`

- [ ] **Step 1: 写失败测试**

追加到 `tests/test_cli.py`：

```python
def test_cli_web_wires_to_serve(monkeypatch):
    from loopflow import cli, web

    seen = {}
    monkeypatch.setattr(web, "serve",
                        lambda **kw: seen.update(kw))

    cli.main(["web", "--port", "9999", "--no-open"])

    assert seen == {"port": 9999, "open_browser": False}


def test_cli_web_defaults(monkeypatch):
    from loopflow import cli, web

    seen = {}
    monkeypatch.setattr(web, "serve", lambda **kw: seen.update(kw))

    cli.main(["web"])

    assert seen == {"port": 8787, "open_browser": True}
```

- [ ] **Step 2: 跑测试确认失败**

```bash
python3.11 -m pytest tests/test_cli.py -k web -v
```

Expected: FAIL —— `argparse` 报 `invalid choice: 'web'`

- [ ] **Step 3: 加 `Handler` + `serve`**

追加到 `loopflow/web.py` 末尾：

```python
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        # 每次请求开一条新连接(sqlite3 连接不跨线程),用 closing 关掉。
        # 注意:`with sqlite3.connect(...)` 只提交事务、**不关连接** —— 看板每 5s 刷一次,
        # 不关就是 FD 泄漏(MCP 当初踩过同一个坑,见 CLAUDE.md)。
        with closing(core.connect(core.db_path())) as conn:
            body = render_page(conn).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass                                # 别把每次自动刷新都刷进终端


def serve(port=8787, open_browser=True):
    url = f"http://127.0.0.1:{port}"
    httpd = HTTPServer(("127.0.0.1", port), Handler)   # 只绑本机 —— 故无需认证
    print(f"loopflow 看板: {url}   （Ctrl-C 停）")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停了。")
```

- [ ] **Step 4: 加 CLI 子命令**

`loopflow/cli.py`：顶部 import 改为

```python
from loopflow import core, daemon, web
```

在 `cmd_history` 之后加：

```python
def cmd_web(args):
    web.serve(port=args.port, open_browser=not args.no_open)
```

在 `build_parser()` 里，`sub.add_parser("status")...` 那行之后加：

```python
    w = sub.add_parser("web")
    w.add_argument("--port", type=int, default=8787)
    w.add_argument("--no-open", action="store_true")
    w.set_defaults(func=cmd_web)
```

- [ ] **Step 5: 跑测试确认通过**

```bash
python3.11 -m pytest tests/test_cli.py -v
```

Expected: 全部 PASS

- [ ] **Step 6: 跑全量回归**

```bash
./scripts/regression.sh
```

Expected: 全绿

- [ ] **Step 7: 提交**

```bash
git add loopflow/web.py loopflow/cli.py tests/test_cli.py
git commit -m "feat(cli): loopflow web 子命令(只绑 127.0.0.1:8787,默认开浏览器)"
```

---

## Task 6: 实盘验收 + 文档

**Files:**
- Modify: `README.md`（加 `loopflow web` 一节）
- Modify: `CLAUDE.md`（架构一节加 `web.py`；不变式一节加心跳/causation_id）
- Modify: `docs/acceptance-manual.md`（加看板验收项）

- [ ] **Step 1: 拿真库真跑一次**

```bash
python3.11 -m pip install -e ".[dev]"
loopflow web --no-open
```

另开一个终端 `curl -s http://127.0.0.1:8787 | head -40`，确认返回 HTML 且含 `loopflow`。

**Expected**：页面显示 `未运行`（用户的 launchd plist 当前是 `.disabled` 状态）、事件计数 `done=7`、事件流里是那 7 条冒烟事件（`causation_id` 全为 NULL —— 存量行不回填，每条都是自己一趟）。

- [ ] **Step 2: 起 daemon，确认状态从「未运行」翻成「运行中」**

```bash
loopflow run        # 前台起
```

刷新页面 → daemon 状态应变为 **运行中**，心跳「N 秒前」持续刷新。Ctrl-C 停掉 daemon，等 15 秒后刷新 → 应变为 **未运行**。

这一步是整个看板的核心验收：**它必须能如实反映 daemon 的死活**。

- [ ] **Step 3: 造一趟真流程，确认因果链画得出来**

```bash
loopflow loop add echo1 --trigger 'event:kick' --agent claude \
  --prompt '原样打印一行:EMIT downstream done-{payload}'
loopflow emit kick hello
loopflow run        # 让它跑一轮
```

刷新页面，展开 `kick` 那条 → 「这一趟」应显示 `#N → #N+1`，根事件为 `#N`。

- [ ] **Step 4: 更新 README**

在 README「MCP server」一节**之前**插入：

```markdown
### Web 看板(看 daemon 死活 / loop / 事件流)

    loopflow web              # 开 http://127.0.0.1:8787,自动开浏览器
    loopflow web --no-open    # 不开浏览器

只读看板 —— 左栏是 daemon 状态(心跳 + 进程 + launchd)、事件计数、workflow/loop 树;
右栏是最近 50 条事件,点开任一条可看 payload、EMIT 输出、以及**这一趟流程的因果链**。
只绑 `127.0.0.1`,页面每 5 秒自刷(展开明细时暂停)。

放行 gate / 重入队死信 / 增删 loop 仍走 CLI —— 看板不写库。

daemon 状态有四种:**运行中**(心跳新鲜)、**正在执行 <loop>**(长跑 agent 阻塞了轮询,
不是故障)、**轮询停摆**(进程还在但循环卡死)、**未运行**(进程没了)。
```

- [ ] **Step 5: 更新 CLAUDE.md**

「架构」一节的模块列表加一条（放在 `mcp.py` 之后）：

```markdown
- **`web.py`** — 只读看板。`loopflow web` 起 stdlib `http.server`(只绑 127.0.0.1:8787),服务端拼 HTML,零依赖零构建。`render_page(conn)` 是纯函数(测试直接调,不起 server);`health()` 判四态(ok/busy/stalled/down)。**只读不写**——ack/replay/emit 仍走 CLI。
```

「必须理解的不变式」一节加两条：

```markdown
- **心跳与 running 标记**:`poll_once` 每轮 `core.beat()` 写 `meta.last_poll_at`;拉起 agent 前后用 `core.set_running()` 标记(`try/finally` 兜异常)。**这是唯一能区分「长跑 agent 阻塞轮询」与「轮询卡死」的信号**——`exec_agent` 是同步 `subprocess.run`,agent 跑 10 分钟期间心跳必然陈旧,没有 running 标记看板就会误报停摆。
- **因果链**:下游 emit 带 `causation_id=<触发它的事件 id>`;根事件(cron / `loopflow emit` / MCP)的 `causation_id` 为 NULL。**`causation_id IS NULL` 即一趟流程的起点**(ADR-0003:流程实例不设实体,由因果链根标识)。`core.event_chain(conn, event_id)` 从任一节点还原整条链。
```

「架构」开头的 schema 描述从「三表」改为「四表:`loops` / `workflows` / `events` / `meta`」。

- [ ] **Step 6: 更新验收清单**

`docs/acceptance-manual.md` 末尾加一节：

```markdown
## G. Web 看板

- [ ] `loopflow web` 开得起来,浏览器能打开 `http://127.0.0.1:8787`
- [ ] **daemon 死活如实反映**:daemon 没起时显示「未运行」;`loopflow run` 起来后刷新显示「运行中」且心跳在走;Ctrl-C 停掉、等 15 秒后刷新变回「未运行」
- [ ] **长跑 agent 不误报**:给某 loop 挂一个跑 ≥ 1 分钟的真 agent,执行期间页面显示「正在执行 <loop>」而**不是**「轮询停摆」
- [ ] **因果链可见**:跑通一条 A --EMIT--> B 的链,展开 A 能看到「这一趟 #A → #B」
- [ ] 死信行标红、gate 行标黄,`loopflow replay <id>` 后刷新页面状态回到 pending
- [ ] 展开某条事件明细时页面**不会**在 5 秒后自己刷掉
```

- [ ] **Step 7: 跑全量回归 + 提交**

```bash
./scripts/regression.sh
git add README.md CLAUDE.md docs/acceptance-manual.md
git commit -m "docs: Web 看板用法(README) + 架构与不变式(CLAUDE.md) + 验收项(G 节)"
```

- [ ] **Step 8: 开 PR**

```bash
git push -u origin feat/web-dashboard
gh pr create --title "feat: Web 只读看板(daemon 心跳 / loop 拓扑 / 事件流 / 因果链)" --body "$(cat <<'EOF'
## 做了什么

给 loopflow 加一个只读 Web 看板 —— `loopflow web` 开 `127.0.0.1:8787`。

起因:项目功能齐备但从没真跑起来,根因之一是**没有观测**——`loopflow status` 读得出事件计数,却读不出 daemon 是死是活(三张表全是业务数据,daemon 的存活一个字都没记)。

## 三块改动

1. **`core.py`** — 新增 KV `meta` 表(daemon 心跳 `last_poll_at` + 正在执行的 `running_loop`)、`events.causation_id` 列(幂等 ALTER,存量库也补得上)、`event_chain()` 还原一趟流程。
2. **`daemon.py`** — `poll_once` 每轮写心跳;拉 agent 前后打 running 标记(`try/finally` 兜异常);下游 emit 带 `causation_id`。
3. **`web.py`**(新) — stdlib `http.server` + 服务端拼 HTML,**零新依赖零构建**。`render_page(conn)` 是纯函数,测试直接调不起 server。

## 概念上的守线

依 `CONTEXT.md` + ADR-0003:**Workflow 是分组不是运行实体**(页面上只有名字,没有状态)、**Run 不是实体**(右栏事件流就是 run 历史,不另设列表)、**一趟流程由因果链根事件标识**(不设实体,渲染成展开行里的一条链)。

## 设计与原型

- Spec: `docs/specs/2026-07-13-web-dashboard-design.md`
- Plan: `docs/plans/2026-07-13-web-dashboard.md`
- 视觉稿: Paper 文件 `Loopflow WebUI`(maritime 配色 —— 航海信号灯的右舷绿/左舷红/钠灯琥珀恰好对应 done/dead/waiting)

## 明确没做

写操作(ack/replay/emit 仍走 CLI)、run 耗时(events 无起止时间列)、因果链泳道图、过滤搜索、认证(只绑 127.0.0.1)。

🤖 Generated with [Claude Code](https://claude.com/claude-code)

https://claude.ai/code/session_01LPZPdjxcVcSAKHw5MHLqj9
EOF
)"
```

---

## Self-Review

**Spec 覆盖**（逐节对表）：

| Spec 节 | 落在哪个 Task |
|---|---|
| §1 纯只读 / 新文件 + 子命令 | Task 3–5（`web.py` + `cmd_web`；无任何写路径） |
| §2 stdlib http.server / 只绑 127.0.0.1 / `<details>` / 刷新暂停 | Task 4（`JS`）+ Task 5（`serve`） |
| §3.1 现成三表 SELECT | Task 4（`_render_counts` / `_render_topology` / `_render_events`） |
| §3.2 心跳 meta 表 + 15s 阈值 | Task 1（`beat`）+ Task 2（`poll_once`）+ Task 3（`STALE_FACTOR`） |
| §3.3 进程探测 pgrep / launchctl | Task 3（`probe_process`） |
| §3.4 `causation_id` 幂等 ALTER | Task 1（`init_schema`）+ Task 2（两处 emit） |
| §4 两栏页面 + 三概念落点 | Task 4（`render_page`；Workflow 无状态、Run 无独立列表） |
| §4.1 maritime 色值 / Inter + JetBrains Mono | Task 4（`CSS`） |
| §5 测试 | Task 1–5 各自的测试 + Task 6 实盘 |
| §6 YAGNI 清单 | 全程不实现 |

**新增于 spec 之外的一项**：`running_loop` 标记（`busy` 态）。理由——`exec_agent` 是同步阻塞的，长跑 agent 期间心跳必然陈旧，只做心跳会把「正在干活」误报成「轮询停摆」。这是审 spec 时当面提出、用户默认继续的那个坑，必须在实现里堵掉，否则看板第一天就会骗人。

**占位符扫描**：无 TBD / TODO；每个代码步骤都是可直接粘贴运行的完整代码。

**类型一致性**：`set_meta(conn, key, value)` / `get_meta(conn, key)` / `beat(conn, now=None)` / `set_running(conn, loop_id, now=None)` / `event_chain(conn, event_id)` / `emit_event(..., causation_id=None)` / `probe_process() -> (pid, launchd)` / `health(conn, now, probe) -> dict` / `render_page(conn, now, probe) -> str` / `serve(port, open_browser)` —— Task 2/3/4/5 的调用与 Task 1/3/4 的定义逐一对得上。`health()` 返回的键（`state` / `label` / `beat_ago` / `pid` / `launchd` / `running` / `running_ago`）与 `_render_health` 读的键一致。
