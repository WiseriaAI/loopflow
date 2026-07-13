from datetime import datetime
from loopflow import core


def test_schema_creates_three_tables(db):
    names = {row["name"] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"loops", "workflows", "events"} <= names


def test_events_has_acked_and_loop_id_columns(db):
    cols = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
    assert {"acked", "loop_id", "dedup_key", "exit_code", "output_summary"} <= cols


def test_register_and_get_loop(db):
    core.register_loop(db, "triage", "cron:0 */6 * * *", "claude", "分诊: {payload}")
    loop = core.get_loop(db, "triage")
    assert loop["trigger_type"] == "cron"
    assert loop["trigger_value"] == "0 */6 * * *"
    assert loop["agent"] == "claude"
    assert loop["gate"] == 0


def test_register_event_trigger_splits_on_first_colon(db):
    core.register_loop(db, "impl", "event:ready-to-impl", "claude", "do")
    loop = core.get_loop(db, "impl")
    assert loop["trigger_type"] == "event"
    assert loop["trigger_value"] == "ready-to-impl"


def test_register_rejects_bad_trigger(db):
    import pytest
    with pytest.raises(ValueError):
        core.register_loop(db, "x", "hourly", "claude", "p")


def test_list_and_remove_loop(db):
    core.register_loop(db, "a", "cron:* * * * *", "claude", "p")
    core.register_loop(db, "b", "event:e", "claude", "p")
    assert {l["id"] for l in core.list_loops(db)} == {"a", "b"}
    core.remove_loop(db, "a")
    assert {l["id"] for l in core.list_loops(db)} == {"b"}
    assert core.get_loop(db, "a") is None


def test_update_loop_changes_field_and_ignores_unknown(db):
    core.register_loop(db, "a", "cron:* * * * *", "claude", "old")
    core.update_loop(db, "a", prompt="new", bogus="x")
    assert core.get_loop(db, "a")["prompt"] == "new"


def test_create_and_list_workflow(db):
    core.create_workflow(db, "pipe", "分诊pipeline")
    wfs = core.list_workflows(db)
    assert wfs[0]["id"] == "pipe"
    assert wfs[0]["name"] == "分诊pipeline"


def test_workflow_status_lists_member_loops(db):
    core.create_workflow(db, "pipe", "p")
    core.register_loop(db, "triage", "cron:* * * * *", "claude", "p",
                       workflow_id="pipe")
    core.register_loop(db, "solo", "event:e", "claude", "p")  # 未归组
    st = core.get_workflow_status(db, "pipe")
    assert st["workflow"]["name"] == "p"
    ids = {l["loop_id"] for l in st["loops"]}
    assert ids == {"triage"}                 # 只含本 workflow 的 loop
    assert st["loops"][0]["last_status"] is None   # 尚无运行记录


def test_emit_returns_id_and_is_pending(db):
    eid = core.emit_event(db, "ready", payload="issue-1")
    assert isinstance(eid, int)
    ev = core.list_events(db, status="pending")[0]
    assert ev["type"] == "ready" and ev["payload"] == "issue-1"


def test_dedup_key_drops_duplicate(db):
    assert core.emit_event(db, "e", dedup_key="k1") is not None
    assert core.emit_event(db, "e", dedup_key="k1") is None
    assert len(core.list_events(db)) == 1


def test_ack_sets_acked_and_pending(db):
    eid = core.emit_event(db, "e")
    core.mark(db, eid, "waiting_human")
    core.ack(db, eid)
    ev = core.list_events(db, status="pending")[0]
    assert ev["id"] == eid and ev["acked"] == 1


def test_replay_resets_attempts_and_pending(db):
    eid = core.emit_event(db, "e")
    core.bump_attempts(db, eid)
    core.bump_attempts(db, eid)
    core.mark(db, eid, "dead")
    core.replay(db, eid)
    ev = core.list_events(db, status="pending")[0]
    assert ev["id"] == eid and ev["attempts"] == 0


def test_connect_upgrades_legacy_db_without_causation_id(tmp_path):
    """Task 1 之前建的老库(events 表无 causation_id 列)必须能被平滑升级。

    core.connect() 是 cli/mcp/daemon/web 的唯一入口 —— 它一抛异常,
    用户的 loopflow 就全线开不了机(不是页面降级,是每条命令都崩)。

    conftest 的 db fixture 每次都建全新的库,天然看不到这个问题。
    """
    import sqlite3

    p = str(tmp_path / "legacy.db")
    old = sqlite3.connect(p)
    old.executescript("""
    CREATE TABLE events (
      id INTEGER PRIMARY KEY, type TEXT NOT NULL, payload TEXT,
      status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
      acked INTEGER NOT NULL DEFAULT 0, loop_id TEXT, created_at TEXT NOT NULL,
      dedup_key TEXT UNIQUE, exit_code INTEGER, output_summary TEXT
    );
    INSERT INTO events (type, status, created_at)
    VALUES ('历史事件', 'done', '2026-07-01T00:00:00');
    """)
    old.commit()
    old.close()

    conn = core.connect(p)          # 修复前:OperationalError: no such column
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(events)")]
        assert "causation_id" in cols                    # 列补上了

        idx = [r[1] for r in conn.execute("PRAGMA index_list(events)")]
        assert "idx_events_causation" in idx             # 索引也建上了

        rows = conn.execute("SELECT type, status FROM events").fetchall()
        assert [tuple(r) for r in rows] == [("历史事件", "done")]   # 老数据没丢

        core.connect(p).close()                          # 再连一次 —— 幂等
    finally:
        conn.close()


def test_replay_clears_journal(db):
    eid = core.emit_event(db, "go")
    core.record_run(db, eid, "triage", 0, "EMIT ready x")   # 模拟已成功执行
    core.mark(db, eid, "done")
    core.replay(db, eid)
    ev = core.list_events(db, status="pending")[0]
    assert ev["id"] == eid and ev["attempts"] == 0
    assert ev["exit_code"] is None            # journal 已清 → 下轮真重跑
    assert ev["output_summary"] is None


def test_status_counts_by_status(db):
    a = core.emit_event(db, "e")
    b = core.emit_event(db, "e2")
    core.mark(db, b, "dead")
    st = core.status(db)
    assert st == {"pending": 1, "done": 0, "dead": 1, "waiting_human": 0}


def test_query_history_filters_by_loop_id(db):
    a = core.emit_event(db, "e")
    b = core.emit_event(db, "e2")
    core.record_run(db, a, "triage", 0, "EMIT ready x")
    core.record_run(db, b, "impl", 1, "")
    hist = core.query_history(db, loop_id="triage")
    assert len(hist) == 1 and hist[0]["exit_code"] == 0
    assert len(core.query_history(db)) == 2


def test_match_field_variants():
    assert core._match_field("*", 5, 0, 59) is True
    assert core._match_field("5", 5, 0, 59) is True
    assert core._match_field("5", 6, 0, 59) is False
    assert core._match_field("1-3", 2, 0, 59) is True
    assert core._match_field("1-3", 4, 0, 59) is False
    assert core._match_field("1,4,7", 4, 0, 59) is True
    assert core._match_field("*/15", 30, 0, 59) is True
    assert core._match_field("*/15", 31, 0, 59) is False
    assert core._match_field("10-30/5", 25, 0, 59) is True
    assert core._match_field("10-30/5", 26, 0, 59) is False


def test_cron_due_every_minute():
    assert core.cron_due("* * * * *", datetime(2026, 7, 2, 13, 37)) is True


def test_cron_due_every_6_hours():
    assert core.cron_due("0 */6 * * *", datetime(2026, 7, 2, 12, 0)) is True
    assert core.cron_due("0 */6 * * *", datetime(2026, 7, 2, 13, 0)) is False
    assert core.cron_due("0 */6 * * *", datetime(2026, 7, 2, 12, 1)) is False


def test_cron_dow_sunday_is_zero():
    # 2026-07-05 是周日
    assert core.cron_due("0 0 * * 0", datetime(2026, 7, 5, 0, 0)) is True
    assert core.cron_due("0 0 * * 0", datetime(2026, 7, 6, 0, 0)) is False


def test_cron_dom_dow_or_semantics():
    # 日=1 或 周=一:2026-07-06 是周一(非1号)也应命中
    expr = "0 0 1 * 1"
    assert core.cron_due(expr, datetime(2026, 7, 1, 0, 0)) is True   # 1号
    assert core.cron_due(expr, datetime(2026, 7, 6, 0, 0)) is True   # 周一
    assert core.cron_due(expr, datetime(2026, 7, 7, 0, 0)) is False  # 都不是


def test_render_prompt_substitutes():
    out = core.render_prompt("分诊 {event_type}: {payload}", "ready", "issue-1")
    assert out == "分诊 ready: issue-1"


def test_render_prompt_none_payload():
    assert core.render_prompt("do {payload}", "e", None) == "do "


def test_render_prompt_leaves_literal_braces():
    # prompt 里含 JSON 花括号不应报错
    assert core.render_prompt('输出 {"a":1}', "e", None) == '输出 {"a":1}'


def test_parse_emits_multiple_lines():
    out = "noise\nEMIT ready issue-1\nmore\nEMIT done\n"
    assert core.parse_emits(out) == [("ready", "issue-1"), ("done", "")]


def test_grep_emit_keeps_only_emit_lines():
    out = "log\nEMIT ready x\nlog2\nEMIT go\n"
    assert core.grep_emit(out) == "EMIT ready x\nEMIT go"


def test_connect_creates_missing_parent_dir(tmp_path):
    nested = tmp_path / "does" / "not" / "exist" / "loopflow.db"
    conn = core.connect(str(nested))
    assert nested.exists()
    conn.close()


def test_agents_config_roundtrip(tmp_path):
    p = str(tmp_path / "agents.toml")
    core.write_agents_config(p, {"claude": "claude -p {prompt}",
                                 "codex": "codex exec {prompt}"})
    agents = core.load_agents(p)
    assert agents["claude"] == "claude -p {prompt}"
    assert agents["codex"] == "codex exec {prompt}"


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


def test_event_chain_survives_cycle(db):
    """因果图成环时不能死循环 —— 看板每刷一次页每行都调 event_chain,
    单线程 server 上一条坏数据会把整个页面永久冻死。

    用 signal.alarm 兜底:如果将来有人把 visited 兜环去掉,这条测试要
    FAIL/ERROR,不能永久挂住把整个回归门禁(./scripts/regression.sh)拖死。
    本机没有 timeout(1),pytest-timeout 违反"不新增依赖" —— signal.alarm
    是零依赖的标准库方案。
    """
    import signal

    def _boom(signum, frame):
        raise TimeoutError("event_chain 死循环了 —— 环检测被破坏")

    a = core.emit_event(db, "a")
    b = core.emit_event(db, "b", causation_id=a)
    c = core.emit_event(db, "c", causation_id=b)
    db.execute("UPDATE events SET causation_id=? WHERE id=?", (c, a))   # a→c→b→a
    db.commit()

    old = signal.signal(signal.SIGALRM, _boom)
    signal.alarm(5)                     # 兜住死循环:挂死会拖垮整个回归门禁
    try:
        chain = [r["id"] for r in core.event_chain(db, a)]
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)

    assert chain == [a, b, c]                              # 每个节点恰好一次,不重复


def test_event_chain_dangling_causation_returns_self(db):
    """causation_id 指向不存在的行时,至少要把事件自己还回来,不能返回空。"""
    a = core.emit_event(db, "a", causation_id=9999)
    assert [r["id"] for r in core.event_chain(db, a)] == [a]


def test_event_chain_unknown_event_returns_empty(db):
    assert core.event_chain(db, 12345) == []


def test_causation_id_is_indexed(db):
    """event_chain 下探时每个节点都 SELECT ... WHERE causation_id=? ——
    没索引就是全表扫。一条 2 万节点的 runaway 链(v0 无环检测,见 CLAUDE.md)
    下,全表扫让看板渲染耗时 8.9 秒,超过它自己 5 秒的刷新间隔。"""
    plan = db.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM events WHERE causation_id=?", (1,)
    ).fetchall()
    detail = " ".join(str(r["detail"]) for r in plan)

    assert "idx_events_causation" in detail, f"没走索引: {detail}"
    assert "SCAN events" not in detail, f"在全表扫: {detail}"


def test_event_chain_only_selects_needed_columns(db):
    """event_chain 只有一个调用方(web.py `_chain_cached`),所有消费者
    (web + 全部测试)只读 r["id"] 和 r["causation_id"] —— SELECT * 物化整个
    连通分量,内存随链长线性(6 万节点 153MB),没必要带上其它列。"""
    a = core.emit_event(db, "a", payload="不该被 event_chain 拉出来的大字段")
    row = core.event_chain(db, a)[0]

    assert set(row.keys()) == {"id", "causation_id"}


def test_detect_agents_writes_absolute_paths(monkeypatch):
    """launchd 用最小 PATH —— agents.toml 里必须是绝对路径,裸名会 FileNotFoundError。"""
    monkeypatch.setattr(core.shutil, "which",
                        lambda name: f"/Users/x/.local/bin/{name}")
    agents = core.detect_agents()
    assert agents["claude"].startswith("/Users/x/.local/bin/claude ")
    assert agents["codex"].startswith("/Users/x/.local/bin/codex ")
    assert "{prompt}" in agents["claude"]      # 占位符还在


def test_detect_agents_skips_missing(monkeypatch):
    monkeypatch.setattr(core.shutil, "which", lambda name: None)
    assert core.detect_agents() == {}
