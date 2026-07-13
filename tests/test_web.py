from datetime import datetime, timedelta

import pytest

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


def test_health_uses_daemon_reported_poll_interval(db):
    """看板必须用 daemon 自报的轮询间隔算陈旧阈值 —— 各进程各读各的 env
    会让「daemon 设了 60s、看板用默认 5s」永久误报停摆。"""
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.set_meta(db, "poll_interval", "60")          # daemon 自报 60s
    core.beat(db, now=now - timedelta(seconds=100))   # 100s 前 —— 按默认 5s 早该判停摆了

    h = web.health(db, now=now, probe=_probe())

    assert h["state"] == "ok"      # 60×3=180s 阈值内,仍然健康


def test_health_detects_crash_restart_loop(db):
    """daemon 每几秒崩一次被 KeepAlive 拉起时,心跳永远新鲜 —— 看板不能说「运行中」。

    真实事故:agents.toml 裸命令名 + launchd 最小 PATH → 2 分钟崩 20 次,
    看板全程显示「运行中」。看板存在的理由就是别让这种事发生。
    """
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.set_meta(db, "prev_started_at", (now - timedelta(seconds=6)).isoformat(timespec="seconds"))
    core.set_meta(db, "started_at", (now - timedelta(seconds=2)).isoformat(timespec="seconds"))
    core.beat(db, now=now - timedelta(seconds=1))      # 心跳很新鲜 —— 陷阱就在这

    h = web.health(db, now=now, probe=_probe())

    assert h["state"] == "crashloop"
    assert h["label"] == "崩溃重启中"


def test_health_ok_after_one_clean_restart(db):
    """一次正常重启不是崩溃循环 —— 进程熬过一个轮询周期后告警必须消失。"""
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.set_meta(db, "prev_started_at", (now - timedelta(hours=5)).isoformat(timespec="seconds"))
    core.set_meta(db, "started_at", (now - timedelta(minutes=10)).isoformat(timespec="seconds"))
    core.beat(db, now=now - timedelta(seconds=2))

    h = web.health(db, now=now, probe=_probe())

    assert h["state"] == "ok"


def test_health_ok_when_current_process_survived(db):
    """上个进程是崩的,但当前这个已经活过一个轮询周期 —— 循环结束了,不该再报警。"""
    now = datetime(2026, 7, 13, 10, 0, 0)
    core.set_meta(db, "prev_started_at", (now - timedelta(seconds=65)).isoformat(timespec="seconds"))
    core.set_meta(db, "started_at", (now - timedelta(seconds=60)).isoformat(timespec="seconds"))
    core.beat(db, now=now - timedelta(seconds=1))

    h = web.health(db, now=now, probe=_probe())

    assert h["state"] == "ok"       # uptime 60s > stale_after(15s) → 循环已结束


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


def test_render_events_walks_each_chain_once(db):
    """50 行同属一趟时,因果图只该走一遍。

    不 memo 的话,一条 runaway loop 攒出的长链会让每次刷页发几十万条 SQL、
    耗时数秒 —— 单线程 server 上看板会在你最需要它时卡死。
    """
    core.register_loop(db, "l", "event:kick", "fake", "p")
    prev = core.emit_event(db, "kick")
    for i in range(60):                          # 一条 61 节点的长链
        prev = core.emit_event(db, f"e{i}", causation_id=prev)

    n = 0

    def count(_sql):
        nonlocal n
        n += 1

    db.set_trace_callback(count)
    try:
        web.render_page(db, probe=lambda: (None, False))
    finally:
        db.set_trace_callback(None)

    # memo 后是数百条;不 memo 是上万条(50 行 × 61 节点的重复图走)
    assert n < 1000, f"render_page 发了 {n} 条 SQL —— 因果链没被 memo"


def test_render_page_shows_the_db_it_actually_renders(db):
    """页头的库路径必须来自 conn 自己,不能来自环境变量 —— 否则页面在骗人。"""
    real = [r[2] for r in db.execute("PRAGMA database_list").fetchall()
            if r[1] == "main"][0]

    page = web.render_page(db, probe=lambda: (None, False))

    assert real in page                          # 显示的就是正在渲染的这个库


def test_render_chain_clips_long_chain(db):
    """长链不能每行都铺完 —— 2 万节点的 runaway 链会让单次渲染吐 63MB、耗时 8.6s,
    而且没人读得下 2000 个 chip。"""
    core.register_loop(db, "l", "event:kick", "fake", "p")
    prev = core.emit_event(db, "kick")
    for i in range(200):                          # 201 节点的长链
        prev = core.emit_event(db, f"e{i}", causation_id=prev)

    page = web.render_page(db, probe=lambda: (None, False))

    assert "省略" in page
    # 不截断的话是 50 行 × 201 节点 ≈ 上万个 chip
    assert page.count('class="chip') < 50 * web._CHAIN_MAX + 50


def test_clip_chain_always_keeps_root_focus_and_tail(db):
    """截断后,根事件 / 末端 / 本条自己必须还在 —— 用户得看得见自己在哪。"""
    core.register_loop(db, "l", "event:kick", "fake", "p")
    prev = core.emit_event(db, "kick")
    ids = [prev]
    for i in range(60):
        prev = core.emit_event(db, f"e{i}", causation_id=prev)
        ids.append(prev)

    chain = core.event_chain(db, ids[30])
    items, omitted = web._clip_chain(chain, ids[30])
    shown = [r["id"] for r in items if r is not None]

    assert omitted > 0
    assert ids[0] in shown            # 根
    assert ids[-1] in shown           # 末端
    assert ids[30] in shown           # 本条
    assert len(shown) <= web._CHAIN_MAX


def test_clip_chain_leaves_short_chain_alone(db):
    """短链不截断,一个都不少。"""
    core.register_loop(db, "l", "event:kick", "fake", "p")
    prev = core.emit_event(db, "kick")
    ids = [prev]
    for i in range(3):
        prev = core.emit_event(db, f"e{i}", causation_id=prev)
        ids.append(prev)

    chain = core.event_chain(db, ids[0])
    items, omitted = web._clip_chain(chain, ids[0])

    assert omitted == 0
    assert [r["id"] for r in items] == ids


def test_replayed_loop_dot_is_not_red(db):
    """replay 清掉 exit_code(=NULL),那不是失败 —— 圆点不该是红的。"""
    core.register_loop(db, "triage", "event:kick", "fake", "p")
    eid = core.emit_event(db, "kick")
    core.record_run(db, eid, "triage", 1, "")        # 先失败一次
    core.mark(db, eid, "dead")
    core.replay(db, eid)                              # 重入队 → exit_code=NULL

    row_html = web._render_loop(db, core.get_loop(db, "triage"))

    assert "dead" not in row_html
    assert "idle" in row_html


def test_render_chain_fanout_siblings_not_joined_by_arrow(db):
    """fan-out:#2、#3 是 #1 的兄弟(同父),不是父子 —— 箭头不能把它们画成一条直线。"""
    core.register_loop(db, "l", "event:kick", "fake", "p")
    e1 = core.emit_event(db, "kick")
    e2 = core.emit_event(db, "a", causation_id=e1)
    e3 = core.emit_event(db, "b", causation_id=e1)
    e4 = core.emit_event(db, "c", causation_id=e2)

    root_ev = [r for r in core.list_events(db) if r["id"] == e1][0]
    chain_html = web._render_chain(db, root_ev, {})

    i1 = chain_html.index(f'>#{e1}<')
    i2 = chain_html.index(f'>#{e2}<')
    i3 = chain_html.index(f'>#{e3}<')
    i4 = chain_html.index(f'>#{e4}<')

    # e1 → e2 是真正的因果边(e2.causation_id == e1)
    assert '→' in chain_html[i1:i2]
    # e2、e3 是兄弟(都 causation_id == e1),中间不能是 →
    assert '→' not in chain_html[i2:i3]
    assert '·' in chain_html[i2:i3]
    # e3、e4 顺序相邻但不是父子(e4.causation_id == e2,不是 e3),不能是 →
    assert '→' not in chain_html[i3:i4]
    assert '·' in chain_html[i3:i4]


def test_serve_exits_cleanly_when_port_in_use():
    """跑第二次 `loopflow web` 是最可能的用户误操作 —— 不能吐裸 traceback。"""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.listen(1)
    try:
        with pytest.raises(SystemExit) as exc:
            web.serve(port=port, open_browser=False)
        assert "端口" in str(exc.value)
    finally:
        s.close()


def test_render_page_shows_workflow_with_zero_loops(db):
    """刚建好还没挂 loop 的 workflow 完全看不见 —— 页面显示"还没有 loop",
    像是 workflow 创建失败了(_render_topology 只从 list_loops() 建分组)。"""
    core.create_workflow(db, "wf1", "有 loop 的组")
    core.create_workflow(db, "wf2", "空分组")
    core.register_loop(db, "triage", "event:kick", "claude", "p", workflow_id="wf1")

    page = web.render_page(db, probe=_probe())

    assert "wf2" in page
    assert "空分组" in page
    assert "0 loops" in page


def test_http_server_serves_page_and_404s_unknown_path(db, monkeypatch, tmp_path):
    """Handler/serve 目前零覆盖 —— 它们是唯一把 env→DB路径→真 HTTP 串起来的路径。"""
    import threading
    import urllib.error
    import urllib.request
    from http.server import HTTPServer

    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    core.connect(str(tmp_path / "loopflow.db")).close()      # 建库

    httpd = HTTPServer(("127.0.0.1", 0), web.Handler)        # 0 = 让 OS 挑空闲端口
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        r = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5)
        assert r.status == 200
        assert r.headers["Content-Type"] == "text/html; charset=utf-8"
        assert "loopflow" in r.read().decode()

        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nope", timeout=5)
            assert False, "未知路径应当 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        httpd.shutdown()
        t.join(timeout=5)


def test_http_server_serves_page_with_query_string(db, monkeypatch, tmp_path):
    """`/?x=1`(浏览器刷新/缓存破除时常见)不能被精确匹配漏掉 —— 应当等价于 `/`。"""
    import threading
    import urllib.request
    from http.server import HTTPServer

    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    core.connect(str(tmp_path / "loopflow.db")).close()

    httpd = HTTPServer(("127.0.0.1", 0), web.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        r = urllib.request.urlopen(f"http://127.0.0.1:{port}/?x=1", timeout=5)
        assert r.status == 200
        assert "loopflow" in r.read().decode()
    finally:
        httpd.shutdown()
        t.join(timeout=5)
