import sys
from datetime import datetime

from loopflow import core, daemon


def _fake_run(outputs):
    """返回一个 run(template, prompt, workdir, timeout)，按调用次序吐 outputs。"""
    calls = list(outputs)

    def run(template, prompt, workdir, timeout):
        return calls.pop(0)
    return run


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
