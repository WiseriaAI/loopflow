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
