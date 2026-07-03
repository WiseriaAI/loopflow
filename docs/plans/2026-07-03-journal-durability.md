# Journal 崩溃恢复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 daemon 崩溃后重启时，已成功执行的事件补发下游、标 done，而不重跑 agent —— 消除「崩溃在 `record_run` 与 `mark done` 之间 → agent 副作用执行两遍」的正确性 bug。

**Architecture:** journal 数据已全部落库（`record_run` 在 `mark done` 之前就写了 `exit_code` + EMIT 行）。只改消费端三处：① 下游 emit 带 `dedup_key` 使重放幂等；② `poll_once` 在拉 agent 前检查 `exit_code==0` 即命中 journal、只补发下游；③ `replay()` 清 journal 字段，使手动 replay 语义为「真重跑」。零 DDL。

**Tech Stack:** Python ≥ 3.11、SQLite（WAL）、pytest。纯函数已就位（`parse_emits` / `grep_emit`），本计划不新增依赖。

## Global Constraints

- Python ≥ 3.11（用了 `tomllib`）。
- 单向依赖 `mcp/cli/daemon → core`；数据行为只写在 `core.py`，上层是薄壳。
- 测试用 `conftest.py` 的 `db` fixture（tmp_path 建库），注入 `run=` 假 agent，不真起 subprocess。
- 概念权威：`CONTEXT.md` + `docs/adr/0001-0003`；journal 判据 = 编排 effectively-once + agent 步 at-least-once（ADR 精神）。
- 每次功能改动后跑 `./scripts/regression.sh`（装依赖 + 全量 pytest）。

---

## File Structure

- `loopflow/core.py` — 修改 `replay()`（Task 1）。唯一状态源。
- `loopflow/daemon.py` — 修改 `poll_once()`：新增 journal-hit 分支 + 下游 emit 带 dedup_key（Task 2）。
- `loopflow/mcp.py` — 修改 `emit_event` docstring 落地 ADR-0002（Task 2）。
- `tests/test_core.py` — 新增 `test_replay_clears_journal`（Task 1）。
- `tests/test_daemon.py` — 新增 3 个 journal 测试（Task 2）。

---

## Task 1: `replay()` 清 journal 字段

**Files:**
- Modify: `loopflow/core.py:173-176`
- Test: `tests/test_core.py`（新增 `test_replay_clears_journal`）

**Interfaces:**
- Consumes: `core.emit_event`、`core.record_run`、`core.mark`、`core.list_events`（均已存在）。
- Produces: `replay(conn, event_id)` —— 把事件重置为 `status='pending', attempts=0, exit_code=NULL, output_summary=NULL`。Task 2 的「replay 真重跑」依赖此清空（否则会被 journal-hit 跳过）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_core.py` 末尾追加（放在现有 `test_replay_resets_attempts_and_pending` 之后）：

```python
def test_replay_clears_journal(db):
    eid = core.emit_event(db, "go")
    core.record_run(db, eid, "triage", 0, "EMIT ready x")   # 模拟已成功执行
    core.mark(db, eid, "done")
    core.replay(db, eid)
    ev = core.list_events(db, status="pending")[0]
    assert ev["id"] == eid and ev["attempts"] == 0
    assert ev["exit_code"] is None            # journal 已清 → 下轮真重跑
    assert ev["output_summary"] is None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3.11 -m pytest tests/test_core.py::test_replay_clears_journal -v`
Expected: FAIL —— `assert ev["exit_code"] is None` 失败（当前 `replay` 不清 `exit_code`，仍为 0）。

- [ ] **Step 3: 改 `replay()` 最小实现**

`loopflow/core.py:173-176` 现为：

```python
def replay(conn, event_id):
    conn.execute("UPDATE events SET status='pending', attempts=0 WHERE id=?",
                 (event_id,))
    conn.commit()
```

改为：

```python
def replay(conn, event_id):
    conn.execute("UPDATE events SET status='pending', attempts=0, "
                 "exit_code=NULL, output_summary=NULL WHERE id=?", (event_id,))
    conn.commit()
```

- [ ] **Step 4: 跑测试确认通过（含回归旧 replay 测试）**

Run: `python3.11 -m pytest tests/test_core.py -k replay -v`
Expected: PASS —— `test_replay_clears_journal` 与既有 `test_replay_resets_attempts_and_pending` 均绿（旧测试不查 `exit_code`，不受影响）。

- [ ] **Step 5: Commit**

```bash
git add loopflow/core.py tests/test_core.py
git commit -m "fix: replay 清 journal 字段(exit_code/output_summary),语义=真重跑"
```

---

## Task 2: daemon journal-hit 跳过 + 幂等下游 emit

**Files:**
- Modify: `loopflow/daemon.py:49-66`（`poll_once` 内，gate 检查后插入 journal-hit；下游 emit 加 dedup_key）
- Modify: `loopflow/mcp.py:130-133`（`emit_event` docstring 落地 ADR-0002）
- Test: `tests/test_daemon.py`（新增 3 个测试 + 1 个 helper）

**Interfaces:**
- Consumes: Task 1 的 `replay()`（清 journal）；已有 `core.parse_emits`、`core.emit_event(conn, type, payload, dedup_key)`、`core.mark`、`core.record_run`。
- Produces: `poll_once` 的新不变式 —— 对 `exit_code==0 and loop_id` 的 pending 事件，只按 `parse_emits(output_summary)` 补发下游（`dedup_key=f"ev{ev['id']}:{i}"`）并标 done，不调用 `run`。下游 emit 一律带 `dedup_key=f"ev{ev['id']}:{i}"`，`i` 为 `parse_emits` 结果的 0 基序号。

- [ ] **Step 1: 加 helper + 写「崩溃不重拉」失败测试**

在 `tests/test_daemon.py` 的 `_fake_run` 定义之后追加 helper：

```python
def _run_must_not_be_called(template, prompt, workdir, timeout):
    raise AssertionError("journal 命中时不应再拉 agent")
```

在文件末尾追加测试：

```python
def test_journal_hit_skips_agent_rerun(db):
    core.register_loop(db, "triage", "event:go", "claude", "p")
    eid = core.emit_event(db, "go")
    # 模拟:首轮 record_run 已落库(exit_code=0 + EMIT 行),崩溃在 mark 之前(仍 pending)
    core.record_run(db, eid, "triage", 0, "EMIT ready issue-1")
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_run_must_not_be_called)
    assert core.status(db)["done"] == 1            # go 事件已 done
    pend = core.list_events(db, status="pending")
    assert len(pend) == 1                          # 下游恰好一份
    assert pend[0]["type"] == "ready" and pend[0]["payload"] == "issue-1"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python3.11 -m pytest tests/test_daemon.py::test_journal_hit_skips_agent_rerun -v`
Expected: FAIL —— 当前 `poll_once` 无 journal-hit 分支，会调 `_run_must_not_be_called` 抛 `AssertionError`。

- [ ] **Step 3: 改 `poll_once` —— gate 检查后插 journal-hit，下游 emit 加 dedup_key**

`loopflow/daemon.py` 的 `poll_once`，当前 gate 检查到成功分支为（第 49-66 行）：

```python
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
        code, out = run(template, prompt, loop["workdir"], loop["timeout"])
        core.record_run(conn, ev["id"], loop["id"], code, core.grep_emit(out))
        if code == 0:
            for etype, payload in core.parse_emits(out):    # F5 事件流转
                core.emit_event(conn, etype, payload=payload)
            core.mark(conn, ev["id"], "done")
        else:
            core.bump_attempts(conn, ev["id"])
```

改为（① gate 后、拉 agent 前插入 journal-hit 分支；② 成功分支的下游 emit 加 dedup_key）：

```python
        if loop["gate"] and not ev["acked"]:
            core.mark(conn, ev["id"], "waiting_human")  # F9 人机 gate
            continue
        # journal 命中:既往已成功执行(崩溃在 mark 前) → 补发下游 + 标 done,不重跑 agent
        if ev["exit_code"] == 0 and ev["loop_id"]:
            for i, (etype, payload) in enumerate(core.parse_emits(ev["output_summary"])):
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}")
            core.mark(conn, ev["id"], "done")
            continue
        template = agents.get(loop["agent"])
        if template is None:
            core.record_run(conn, ev["id"], loop["id"], 127,
                            f"unknown agent: {loop['agent']}")
            core.mark(conn, ev["id"], "dead")
            continue
        prompt = core.render_prompt(loop["prompt"], ev["type"], ev["payload"])
        code, out = run(template, prompt, loop["workdir"], loop["timeout"])
        core.record_run(conn, ev["id"], loop["id"], code, core.grep_emit(out))
        if code == 0:
            for i, (etype, payload) in enumerate(core.parse_emits(out)):  # F5 事件流转
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}")
            core.mark(conn, ev["id"], "done")
        else:
            core.bump_attempts(conn, ev["id"])
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python3.11 -m pytest tests/test_daemon.py::test_journal_hit_skips_agent_rerun -v`
Expected: PASS。

- [ ] **Step 5: 写「emit 中途崩溃幂等」失败测试并确认通过**

在 `tests/test_daemon.py` 末尾追加：

```python
def test_journal_replay_emit_is_idempotent(db):
    core.register_loop(db, "triage", "event:go", "claude", "p")
    eid = core.emit_event(db, "go")
    # 首轮 record_run 写全两条 EMIT,但崩溃在只 emit 了第一条时
    core.record_run(db, eid, "triage", 0, "EMIT ready a\nEMIT ready b")
    assert core.emit_event(db, "ready", payload="a", dedup_key=f"ev{eid}:0") is not None
    # 第二轮:journal 命中补发,dedup 挡掉重复的第一条
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_run_must_not_be_called)
    ready = [e for e in core.list_events(db) if e["type"] == "ready"]
    assert sorted(e["payload"] for e in ready) == ["a", "b"]   # 恰好两条,无重复
```

Run: `python3.11 -m pytest tests/test_daemon.py::test_journal_replay_emit_is_idempotent -v`
Expected: PASS（Step 3 的 dedup_key 已使补发幂等；`ev{eid}:0` 撞车被丢，`ev{eid}:1` 新插入）。

- [ ] **Step 6: 写「replay 真重跑」失败测试并确认通过（联合 Task 1）**

在 `tests/test_daemon.py` 末尾追加：

```python
def test_replay_reruns_agent(db):
    core.register_loop(db, "triage", "event:go", "claude", "p")
    eid = core.emit_event(db, "go")
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "EMIT ready x")]))
    assert core.status(db)["done"] == 1
    core.replay(db, eid)                      # 清 journal → 重新 pending
    called = {"n": 0}

    def run(template, prompt, workdir, timeout):
        called["n"] += 1
        return (0, "")

    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0), run=run)
    assert called["n"] == 1                    # journal 已清,agent 被再次调用
```

Run: `python3.11 -m pytest tests/test_daemon.py::test_replay_reruns_agent -v`
Expected: PASS（replay 清了 `exit_code`，journal-hit 判据 `exit_code == 0` 为假 → 落到拉 agent 分支）。

- [ ] **Step 7: 落地 ADR-0002 —— `emit_event` docstring 加一句**

`loopflow/mcp.py:130-133` 现为：

```python
@mcp.tool()
def emit_event(type: str, payload: str | None = None,
               dedup_key: str | None = None) -> dict:
    """手动注入一个事件;dedup_key 撞车则丢弃。"""
```

改 docstring 为：

```python
@mcp.tool()
def emit_event(type: str, payload: str | None = None,
               dedup_key: str | None = None) -> dict:
    """手动注入一个事件(系统外投递入口);dedup_key 撞车则丢弃。
    Loop 间流转不走这里,用 stdout 打印 EMIT 行(可被 journal,崩溃重放不重不漏,见 ADR-0002)。"""
```

- [ ] **Step 8: 全量 daemon 测试确认无回归**

Run: `python3.11 -m pytest tests/test_daemon.py -v`
Expected: PASS —— 新增 3 个测试 + 既有 11 个（`test_success_records_and_emits_downstream`、`test_gate_waits_until_acked`、`test_failure_bumps_attempts_then_dead` 等）全绿。
理由：成功/gate 事件首跑时 `exit_code` 为 NULL（`None == 0` 为假），不误命中 journal；失败事件 `exit_code==1`，不命中，重试语义不变。

- [ ] **Step 9: Commit**

```bash
git add loopflow/daemon.py loopflow/mcp.py tests/test_daemon.py
git commit -m "fix: journal 命中跳过 agent 重跑 + 下游 emit 幂等(崩溃恢复)"
```

---

## Task 3: 回归验收

**Files:** 无改动，仅验证。

- [ ] **Step 1: 跑全量回归**

Run: `./scripts/regression.sh`
Expected: 装依赖（校验打包）+ 全量 pytest 全绿（原 57 项 + 本计划新增 4 项）。

- [ ] **Step 2: 若回归含实盘冒烟失败，按 `docs/acceptance-manual.md` 排查**

本计划不改 L3 契约 / launchd，实盘冒烟应不受影响；若红，先确认是否本计划引入（对比 `git stash` 前后）。

---

## Self-Review

**1. Spec coverage（对照 `docs/specs/generic-architecture-impl.md` §1）：**
- §1.1 下游 emit 带 dedup_key → Task 2 Step 3（成功分支）。✓
- §1.2 journal 命中跳过（gate 后、拉 agent 前） → Task 2 Step 3（journal-hit 分支）。✓
- §1.3 replay 清 journal → Task 1。✓
- §1.4 验收①崩溃不重拉 → Task 2 Step 1；②emit 中途崩溃 → Step 5；③replay 真重跑 → Step 6；④回归全绿 → Task 3。✓
- ADR-0002 半个落地（MCP docstring） → Task 2 Step 7。✓

**2. Placeholder scan：** 无 TBD / TODO / “add error handling”；每个 code step 均含完整代码。✓

**3. Type consistency：** 全程 `dedup_key=f"ev{ev['id']}:{i}"`，`i` 恒为 `enumerate(parse_emits(...))` 序号；journal-hit 判据统一 `ev["exit_code"] == 0 and ev["loop_id"]`；journal-hit 补发源为 `ev["output_summary"]`（`record_run` 写入的 `grep_emit` 结果，`parse_emits` 可解析）。Task 2 依赖 Task 1 的 `replay` 清空，Step 6 验证联合行为。✓
