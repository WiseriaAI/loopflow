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
