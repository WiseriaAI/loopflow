import sys
from datetime import datetime

import pytest

from loopflow import core, daemon


def _fake_run(outputs):
    """返回一个 run(template, prompt, workdir, timeout)，按调用次序吐 outputs。"""
    calls = list(outputs)

    def run(template, prompt, workdir, timeout):
        return calls.pop(0)
    return run


def _run_must_not_be_called(template, prompt, workdir, timeout):
    raise AssertionError("journal 命中时不应再拉 agent")


def test_cron_due_enqueues_once_per_minute(db):
    core.register_loop(db, "triage", "cron:* * * * *", "claude", "p")
    now = datetime(2026, 7, 2, 13, 37)
    daemon.poll_once(db, {"claude": "x"}, now=now, run=_fake_run([(0, "")]))
    # 同一分钟再跑一次:cron 不应重复入队(dedup_key 命中)
    daemon.poll_once(db, {"claude": "x"}, now=now, run=_fake_run([(0, "")]))
    cron_evs = [e for e in core.list_events(db) if e["type"] == "__cron__triage"]
    assert len(cron_evs) == 1


def test_success_records_and_emits_downstream(db):
    core.register_loop(db, "triage", "event:go", "claude", "分诊")
    core.emit_event(db, "go")
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "EMIT ready issue-1")]))
    done = core.list_events(db, status="done")
    assert done[0]["type"] == "go" and done[0]["exit_code"] == 0
    assert done[0]["loop_id"] == "triage"
    pend = core.list_events(db, status="pending")
    assert pend[0]["type"] == "ready" and pend[0]["payload"] == "issue-1"


def test_failure_bumps_attempts_then_dead(db):
    core.register_loop(db, "impl", "event:go", "claude", "p")
    core.emit_event(db, "go")
    now = datetime(2026, 7, 2, 1, 0)
    for _ in range(core.MAX_ATTEMPTS):        # 连续失败到达上限
        daemon.poll_once(db, {"claude": "x"}, now=now,
                         run=_fake_run([(1, "boom")]))
    # 再跑一轮:attempts 已达上限 → 进死信,不再执行
    daemon.poll_once(db, {"claude": "x"}, now=now, run=_fake_run([(0, "")]))
    assert core.status(db)["dead"] == 1
    assert core.status(db)["pending"] == 0


def test_gate_waits_until_acked(db):
    core.register_loop(db, "confirm", "event:go", "claude", "p", gate=True)
    eid = core.emit_event(db, "go")
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "")]))
    assert core.status(db)["waiting_human"] == 1
    core.ack(db, eid)
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "EMIT next x")]))
    assert core.status(db)["done"] == 1


def test_unmatched_event_marked_done(db):
    core.emit_event(db, "nobody-subscribes")
    daemon.poll_once(db, {}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([]))
    assert core.status(db)["done"] == 1


def test_unknown_agent_goes_dead(db):
    core.register_loop(db, "x", "event:go", "ghost", "p")
    core.emit_event(db, "go")
    daemon.poll_once(db, {}, now=datetime(2026, 7, 2, 1, 0), run=_fake_run([]))
    ev = core.list_events(db, status="dead")[0]
    assert ev["exit_code"] == 127


def test_exec_agent_prompt_is_single_arg():
    # 打印 argv,验证含空格的 prompt 整体作为一个参数,没被空格再拆
    code, out = daemon.exec_agent(
        f'{sys.executable} -c "import sys;print(repr(sys.argv[1:]))" {{prompt}}',
        "hello world with spaces", None, 10)
    assert code == 0
    assert "hello world with spaces" in out


def test_exec_agent_returns_nonzero():
    code, out = daemon.exec_agent(
        f'{sys.executable} -c "import sys;sys.exit(3)"', "p", None, 10)
    assert code == 3


def test_exec_agent_timeout_returns_124():
    code, out = daemon.exec_agent(
        f'{sys.executable} -c "import time;time.sleep(5)"', "p", None, 1)
    assert code == 124


def test_run_once_calls_poll(db, monkeypatch):
    calls = []
    monkeypatch.setattr(daemon, "poll_once",
                        lambda c, a, **k: calls.append(a))
    daemon.run(db, {"claude": "x"}, once=True)
    assert calls == [{"claude": "x"}]


def test_exec_agent_returns_127_when_binary_missing():
    """agent 二进制找不到 → 127,不能让异常穿透把 daemon 打死。"""
    code, out = daemon.exec_agent("/nonexistent/bin/nope {prompt}", "hi", None, None)
    assert code == 127
    assert "exec 失败" in out


def test_missing_agent_binary_goes_to_dead_letter_not_crash(db):
    """起不动 agent 是一次失败的 run(重试→死信),不是 daemon 的死。

    真实事故:agents.toml 里写了裸名 'claude',launchd 最小 PATH 找不到 →
    FileNotFoundError 穿透 → daemon 崩 → KeepAlive 重拉 → 2 分钟崩 20 次,
    事件永远 pending/attempts=0,死信兜底够不着。
    """
    core.register_loop(db, "l", "event:kick", "ghost", "p")
    eid = core.emit_event(db, "kick")
    agents = {"ghost": "/nonexistent/bin/nope {prompt}"}

    for _ in range(core.MAX_ATTEMPTS + 1):
        daemon.poll_once(db, agents)          # 不该抛异常

    ev = [e for e in core.list_events(db) if e["id"] == eid][0]
    assert ev["status"] == "dead"             # 进了死信,不是永远 pending
    assert ev["exit_code"] == 127


def test_run_notes_boot_time(db):
    daemon.run(db, {}, once=True, sleep=lambda s: None)
    assert core.get_meta(db, "started_at") is not None


def test_run_sleeps_between_polls(db, monkeypatch):
    n = {"i": 0}
    slept = []

    def fake_poll(c, a, **k):
        n["i"] += 1

    def fake_sleep(sec):
        slept.append(sec)
        if n["i"] >= 2:                 # 跑两轮后跳出
            raise KeyboardInterrupt

    monkeypatch.setattr(daemon, "poll_once", fake_poll)
    try:
        daemon.run(db, {}, poll_interval=7, sleep=fake_sleep)
    except KeyboardInterrupt:
        pass
    assert slept and slept[0] == 7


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


def test_journal_hit_completes_even_if_loop_deleted(db):
    core.register_loop(db, "triage", "event:go", "claude", "p")
    eid = core.emit_event(db, "go")
    core.record_run(db, eid, "triage", 0, "EMIT ready issue-1")  # 已成功,崩溃在 mark 前
    core.remove_loop(db, "triage")                               # 崩溃窗口内 loop 被删
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_run_must_not_be_called)
    assert core.status(db)["done"] == 1                          # 收尾不依赖拓扑
    pend = core.list_events(db, status="pending")
    assert len(pend) == 1 and pend[0]["type"] == "ready"         # 下游没丢


def test_replay_rerun_suppresses_duplicate_downstream(db):
    core.register_loop(db, "triage", "event:go", "claude", "p")
    eid = core.emit_event(db, "go")
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "EMIT ready x")]))
    assert len([e for e in core.list_events(db) if e["type"] == "ready"]) == 1
    core.replay(db, eid)                       # 真重跑 agent(下游 dedup 仍抑制重复)
    daemon.poll_once(db, {"claude": "x"}, now=datetime(2026, 7, 2, 1, 0),
                     run=_fake_run([(0, "EMIT ready x")]))
    ready = [e for e in core.list_events(db) if e["type"] == "ready"]
    assert len(ready) == 1                     # dedup_key=ev{eid}:0 撞旧 → 下游仍一条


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


def test_run_clears_stale_running_marker_from_crashed_process(db):
    """daemon 被 SIGKILL 时 running 标记留在库里,没人清。新进程起来必须清掉 ——
    否则看板永远显示「正在执行 xxx」,而且 stalled 态永远触发不了(busy 排在它前面)。"""
    core.set_running(db, "triage")
    assert core.get_meta(db, "running_loop") == "triage"

    daemon.run(db, {}, once=True, sleep=lambda s: None)

    assert core.get_meta(db, "running_loop") is None


def test_poll_once_beats_again_after_long_agent(db):
    """agent 跑完要补一次心跳 —— 顶部那次早陈旧了,否则看板会闪一次假的「轮询停摆」。"""
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    core.emit_event(db, "kick")

    seen = {}

    def slow_agent(*a):
        seen["beat_at_start"] = core.get_meta(db, "last_poll_at")
        return 0, ""

    # 顶部心跳用一个很旧的 now 写入,模拟「这一轮开始得很早」
    daemon.poll_once(db, {"fake": "x {prompt}"},
                     now=datetime(2020, 1, 1, 0, 0, 0), run=slow_agent)

    assert seen["beat_at_start"] == "2020-01-01T00:00:00"      # 顶部那次是旧的
    after = core.get_meta(db, "last_poll_at")
    assert after != "2020-01-01T00:00:00"                       # 跑完补了新的
    assert after > "2025-01-01"                                 # 是真实时刻


def test_run_writes_poll_interval_to_meta(db):
    """daemon 把自己的实际轮询间隔写进 meta —— 看板据此算陈旧阈值,
    否则各进程各读各的 env 会误报停摆(见 test_web.py 对应用例)。"""
    daemon.run(db, {}, poll_interval=45, once=True, sleep=lambda s: None)
    assert core.get_meta(db, "poll_interval") == "45"
