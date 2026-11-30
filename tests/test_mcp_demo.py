"""The MCP server end to end: a real stdio client talks to `python -m askdata.mcp_server` on the demo profile.

Needs the Snowflake demo loaded (profiles/demo/load_snowflake.py) and the SNOWFLAKE_ settings in .env.
Run with:  python -m uv run pytest -m snowflake tests/test_mcp_demo.py -v
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from askdata.config import load_settings

pytestmark = pytest.mark.snowflake
ROOT = Path(__file__).resolve().parent.parent


async def _session_calls(calls: list[tuple[str, dict]]) -> tuple[set[str], list[dict]]:
    server = StdioServerParameters(command=sys.executable, args=["-m", "askdata.mcp_server"], cwd=ROOT,
                                   env={**os.environ, "ASKDATA_PROFILE": "demo"})
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = {tool.name for tool in (await session.list_tools()).tools}
        results = [json.loads((await session.call_tool(name, args)).content[0].text) for name, args in calls]
    return tools, results


def test_a_claude_app_can_use_the_demo_over_mcp():
    if not load_settings().snowflake:
        pytest.skip("the SNOWFLAKE_ settings are not in .env")
    tools, (monday, search) = asyncio.run(_session_calls([
        ("monday_report", {"as_of": "2026-11-27"}),
        ("search_roles", {"query": "data engineer pipelines", "limit": 3}),
    ]))
    assert tools == {"get_metric", "monday_report", "describe_schema", "run_readonly_sql", "search_roles"}
    assert monday["ok"] and monday["data"]["revenue_qtd"] == pytest.approx(299200)  # the demo golden figure
    assert search["ok"] and search["data"]["rows"][0]["role_title"] == "Data Engineer"
    assert search["source"] == "Snowflake keyword search (synthetic data)"
