import sqlite3
from contextlib import closing

from mcp.server.fastmcp import FastMCP

from loopflow import core

mcp = FastMCP("loopflow")


def _conn():
    return core.connect(core.db_path())


def _rows(rows):
    return [dict(r) for r in rows]


def _row(r):
    return dict(r) if r else None


@mcp.tool()
def list_loops() -> list[dict]:
    """列出所有 Loop。"""
    with closing(_conn()) as conn:
        return _rows(core.list_loops(conn))


@mcp.tool()
def get_loop(id: str) -> dict:
    """按 id 读取单个 Loop;未命中返回 {"error": ...}。"""
    with closing(_conn()) as conn:
        return _row(core.get_loop(conn, id)) or {"error": f"loop {id} not found"}


@mcp.tool()
def list_workflows() -> list[dict]:
    """列出所有 Workflow。"""
    with closing(_conn()) as conn:
        return _rows(core.list_workflows(conn))


@mcp.tool()
def get_workflow_status(wf_id: str) -> dict:
    """查 Workflow 整体状态(成员 Loop + 最近结果)。"""
    with closing(_conn()) as conn:
        return core.get_workflow_status(conn, wf_id)


@mcp.tool()
def status() -> dict:
    """事件状态计数:pending/done/dead/waiting_human。"""
    with closing(_conn()) as conn:
        return core.status(conn)


@mcp.tool()
def query_history(loop_id: str | None = None, limit: int = 50) -> list[dict]:
    """查最近运行历史,可按 loop_id 过滤。"""
    with closing(_conn()) as conn:
        return _rows(core.query_history(conn, loop_id=loop_id, limit=limit))


@mcp.tool()
def list_events(status: str | None = None) -> list[dict]:
    """列出事件,可按状态过滤。"""
    with closing(_conn()) as conn:
        return _rows(core.list_events(conn, status=status))


@mcp.tool()
def register_loop(id: str, trigger: str, agent: str, prompt: str,
                  gate: bool = False, workflow_id: str | None = None,
                  workdir: str | None = None, timeout: int | None = None) -> dict:
    """注册一个 Loop。trigger 形如 'cron:0 */6 * * *' 或 'event:ready'。"""
    try:
        with closing(_conn()) as conn:
            core.register_loop(conn, id, trigger, agent, prompt, gate=gate,
                               workflow_id=workflow_id, workdir=workdir, timeout=timeout)
        return {"ok": True, "id": id}
    except (ValueError, sqlite3.IntegrityError) as e:
        return {"error": str(e)}


@mcp.tool()
def update_loop(id: str, trigger: str | None = None, agent: str | None = None,
                prompt: str | None = None, gate: bool | None = None,
                workflow_id: str | None = None, workdir: str | None = None,
                timeout: int | None = None) -> dict:
    """改 Loop 的部分字段(只传的才改)。trigger 形如 'cron:...'/'event:...'。"""
    fields = {}
    if trigger is not None:
        ttype, sep, tval = trigger.partition(":")
        if not sep or ttype not in ("cron", "event"):
            return {"error": f"trigger 必须是 'cron:...' 或 'event:...',得到 {trigger!r}"}
        fields["trigger_type"] = ttype
        fields["trigger_value"] = tval
    for k, v in (("agent", agent), ("prompt", prompt), ("gate", gate),
                 ("workflow_id", workflow_id), ("workdir", workdir), ("timeout", timeout)):
        if v is not None:
            fields[k] = int(v) if k == "gate" else v
    try:
        with closing(_conn()) as conn:
            core.update_loop(conn, id, **fields)
        return {"ok": True, "id": id}
    except (ValueError, sqlite3.IntegrityError) as e:
        return {"error": str(e)}


@mcp.tool()
def remove_loop(id: str) -> dict:
    """删除一个 Loop。"""
    with closing(_conn()) as conn:
        core.remove_loop(conn, id)
    return {"ok": True, "id": id}


@mcp.tool()
def create_workflow(id: str, name: str) -> dict:
    """新建一个 Workflow(命名归组)。"""
    try:
        with closing(_conn()) as conn:
            core.create_workflow(conn, id, name)
        return {"ok": True, "id": id}
    except sqlite3.IntegrityError as e:
        return {"error": str(e)}


@mcp.tool()
def emit_event(type: str, payload: str | None = None,
               dedup_key: str | None = None) -> dict:
    """手动注入一个事件(系统外投递入口);dedup_key 撞车则丢弃。
    Loop 间流转不走这里,用 stdout 打印 EMIT 行(可被 journal,崩溃重放不重不漏,见 ADR-0002)。"""
    with closing(_conn()) as conn:
        eid = core.emit_event(conn, type, payload=payload, dedup_key=dedup_key)
    if eid is None:
        return {"deduped": True, "event_id": None}
    return {"event_id": eid}


@mcp.tool()
def ack(event_id: int) -> dict:
    """放行一个 gate 挂起的事件。"""
    with closing(_conn()) as conn:
        core.ack(conn, event_id)
    return {"ok": True, "event_id": event_id}


@mcp.tool()
def replay(event_id: int) -> dict:
    """把死信事件重新入队。"""
    with closing(_conn()) as conn:
        core.replay(conn, event_id)
    return {"ok": True, "event_id": event_id}


def main():
    mcp.run()


if __name__ == "__main__":
    main()
