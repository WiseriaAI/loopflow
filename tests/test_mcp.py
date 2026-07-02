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
