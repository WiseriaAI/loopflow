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


def test_ago_clamps_negative(db):
    """时钟回拨时不该渲染出「-30 秒前」。"""
    now = datetime(2026, 7, 13, 10, 0, 0)
    future = (now + timedelta(seconds=30)).isoformat(timespec="seconds")
    assert web._ago(future, now) == "0 秒前"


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
