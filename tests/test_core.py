from loopflow import core


def test_schema_creates_three_tables(db):
    names = {row["name"] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"loops", "workflows", "events"} <= names


def test_events_has_acked_and_loop_id_columns(db):
    cols = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
    assert {"acked", "loop_id", "dedup_key", "exit_code", "output_summary"} <= cols
