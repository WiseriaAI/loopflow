import pytest

pytest.importorskip("mcp")  # 没装 mcp extra 的环境优雅跳过

from loopflow import core, mcp as lfmcp


def test_server_object_and_main():
    assert lfmcp.mcp.name == "loopflow"
    assert callable(lfmcp.main)


def test_list_and_get_loop(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    core.register_loop(conn, "triage", "cron:* * * * *", "claude", "分诊")
    conn.close()
    assert [l["id"] for l in lfmcp.list_loops()] == ["triage"]
    assert lfmcp.get_loop("triage")["agent"] == "claude"
    assert "error" in lfmcp.get_loop("nope")


def test_status_history_events(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    eid = core.emit_event(conn, "go", payload="x")
    core.record_run(conn, eid, "triage", 0, "EMIT ready x")
    conn.close()
    assert lfmcp.status()["pending"] == 1
    hist = lfmcp.query_history(loop_id="triage")
    assert len(hist) == 1 and hist[0]["exit_code"] == 0
    assert len(lfmcp.list_events()) == 1


def test_workflow_status_tool(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    core.create_workflow(conn, "pipe", "线")
    core.register_loop(conn, "t", "cron:* * * * *", "claude", "p", workflow_id="pipe")
    conn.close()
    st = lfmcp.get_workflow_status("pipe")
    assert st["workflow"]["name"] == "线"
    assert [l["loop_id"] for l in st["loops"]] == ["t"]


def test_register_update_remove(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    assert lfmcp.register_loop("triage", "cron:* * * * *", "claude", "分诊")["ok"]
    assert lfmcp.get_loop("triage")["trigger_value"] == "* * * * *"
    assert lfmcp.update_loop("triage", trigger="event:go", prompt="new")["ok"]
    l = lfmcp.get_loop("triage")
    assert l["trigger_type"] == "event" and l["trigger_value"] == "go" and l["prompt"] == "new"
    assert lfmcp.remove_loop("triage")["ok"]
    assert "error" in lfmcp.get_loop("triage")


def test_register_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")
    assert "error" in lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")  # 重复 id
    assert "error" in lfmcp.register_loop("b", "hourly", "claude", "p")          # 坏 trigger


def test_update_bad_trigger(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    lfmcp.register_loop("a", "cron:* * * * *", "claude", "p")
    assert "error" in lfmcp.update_loop("a", trigger="nope")


def test_workflow_and_emit_dedup(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    assert lfmcp.create_workflow("pipe", "线")["ok"]
    assert "error" in lfmcp.create_workflow("pipe", "again")             # 重复 id
    r1 = lfmcp.emit_event("go", payload="x", dedup_key="k1")
    assert isinstance(r1["event_id"], int)
    r2 = lfmcp.emit_event("go", payload="x", dedup_key="k1")
    assert r2["deduped"] is True and r2["event_id"] is None


def test_ack_replay(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    conn = core.connect(str(tmp_path / "loopflow.db"))
    eid = core.emit_event(conn, "go")
    core.mark(conn, eid, "dead")
    conn.close()
    assert lfmcp.status()["dead"] == 1
    assert lfmcp.replay(eid)["ok"]
    assert lfmcp.status() == {"pending": 1, "done": 0, "dead": 0, "waiting_human": 0}
