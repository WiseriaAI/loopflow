import sqlite3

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
def list_loops() -> list:
    """列出所有 Loop。"""
    return _rows(core.list_loops(_conn()))


@mcp.tool()
def get_loop(id: str) -> dict:
    """按 id 读取单个 Loop;未命中返回 {"error": ...}。"""
    return _row(core.get_loop(_conn(), id)) or {"error": f"loop {id} not found"}


@mcp.tool()
def list_workflows() -> list:
    """列出所有 Workflow。"""
    return _rows(core.list_workflows(_conn()))


@mcp.tool()
def get_workflow_status(wf_id: str) -> dict:
    """查 Workflow 整体状态(成员 Loop + 最近结果)。"""
    return core.get_workflow_status(_conn(), wf_id)


@mcp.tool()
def status() -> dict:
    """事件状态计数:pending/done/dead/waiting_human。"""
    return core.status(_conn())


@mcp.tool()
def query_history(loop_id: str | None = None, limit: int = 50) -> list:
    """查最近运行历史,可按 loop_id 过滤。"""
    return _rows(core.query_history(_conn(), loop_id=loop_id, limit=limit))


@mcp.tool()
def list_events(status: str | None = None) -> list:
    """列出事件,可按状态过滤。"""
    return _rows(core.list_events(_conn(), status=status))


def main():
    mcp.run()


if __name__ == "__main__":
    main()
