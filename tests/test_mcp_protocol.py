"""真 MCP 协议往返:spawn `python -m loopflow.mcp`,走 stdio JSON-RPC。

补 test_mcp(直调工具函数)之外的真实传输面 —— server 能起、tool schema 正确、
序列化可用。慢一点(起子进程 + 握手),随 pytest 一起跑。
"""
import asyncio
import os
import sys

import pytest

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def _text(result):
    return " ".join(getattr(c, "text", "") for c in result.content)


def test_mcp_stdio_roundtrip(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "loopflow.mcp"],
        env={**os.environ, "LOOPFLOW_HOME": str(tmp_path)},
    )

    async def go():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert {"register_loop", "list_loops", "status"} <= names
                assert len(names) == 14                      # 7 读 + 7 写
                reg = await session.call_tool(
                    "register_loop",
                    {"id": "proto", "trigger": "cron:* * * * *",
                     "agent": "claude", "prompt": "p"})
                assert not reg.isError
                lst = await session.call_tool("list_loops", {})
                assert "proto" in _text(lst)                 # 写→读经真协议往返生效

    asyncio.run(asyncio.wait_for(go(), 30))
