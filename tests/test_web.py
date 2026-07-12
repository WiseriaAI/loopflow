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
