import asyncio
import json

import pytest

from askdata.mcp_server import build_server
from test_tools import make_box


def _tools(server):
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def _call(server, name, args):
    result = asyncio.run(server.call_tool(name, args))
    return json.loads(result.content[0].text)


def test_the_server_offers_exactly_the_toolbox_tools(tmp_path):
    box = make_box(tmp_path=tmp_path)
    assert set(_tools(build_server(box))) == {spec["name"] for spec in box.specs()}


def test_mcp_tool_inputs_match_the_toolbox_definitions(tmp_path):
    # The MCP functions spell out their params; this keeps them from drifting from the toolbox specs.
    box = make_box(tmp_path=tmp_path)
    tools = _tools(build_server(box))
    for spec in box.specs():
        mcp_fields = set(tools[spec["name"]].input_schema["properties"])
        assert mcp_fields == set(spec["input_schema"]["properties"]), spec["name"]


def test_descriptions_come_from_the_toolbox(tmp_path):
    box = make_box(tmp_path=tmp_path)
    tools = _tools(build_server(box))
    for spec in box.specs():
        assert tools[spec["name"]].description == spec["description"]


def test_the_demo_search_tool_is_offered_with_matching_inputs(tmp_path):
    from askdata.sources.snowflake import search_roles_tool
    from test_snowflake import FakeSnowflake

    box = make_box(tmp_path=tmp_path)
    box.extra = {"search_roles": search_roles_tool(FakeSnowflake([{"role_id": "DR1", "client": "C", "role_title": "T",
                                                                   "description": "d", "matched_words": 1}]))}
    server = build_server(box)
    assert set(_tools(server)["search_roles"].input_schema["properties"]) == {"query", "limit"}
    assert _call(server, "search_roles", {"query": "data"})["data"]["rows"][0]["role_id"] == "DR1"


def test_an_extra_tool_without_an_mcp_wrapper_fails_loudly(tmp_path):
    from askdata.tools import ExtraTool, ToolResult

    box = make_box(tmp_path=tmp_path)
    box.extra = {"new_tool": ExtraTool(spec={"name": "new_tool", "description": "d", "input_schema": {}},
                                       run=lambda args: ToolResult(ok=True))}
    with pytest.raises(KeyError, match="new_tool"):
        build_server(box)


def test_every_tool_is_marked_read_only(tmp_path):
    for tool in _tools(build_server(make_box(tmp_path=tmp_path))).values():
        assert tool.annotations.read_only_hint is True


def test_get_metric_returns_the_tool_result_as_json(tmp_path):
    server = build_server(make_box(tmp_path=tmp_path))
    result = _call(server, "get_metric", {"name": "revenue", "start": "2026-10-01", "end": "2026-10-31"})
    assert set(result) == {"ok", "data", "source", "how", "as_of", "caveats"}
    assert result["ok"] and result["data"]["rows"][-1] == {"service": "total", "value": 1250}


def test_a_metric_without_a_start_date_can_be_called(tmp_path):
    server = build_server(make_box(tmp_path=tmp_path))
    result = _call(server, "get_metric", {"name": "revenu", "end": "2026-10-31"})
    assert not result["ok"] and "revenue" in result["caveats"][0]


def test_monday_report_and_describe_schema_work(tmp_path):
    server = build_server(make_box(tmp_path=tmp_path))
    assert _call(server, "monday_report", {"as_of": "2026-10-23"})["data"]["revenue_qtd"] == 800  # tracker revenue
    assert "revenue" in _call(server, "describe_schema", {"source": "metrics"})["data"]["text"]


def test_free_sql_is_still_guarded(tmp_path):
    server = build_server(make_box(tmp_path=tmp_path))
    result = _call(server, "run_readonly_sql", {"source": "data", "sql": "drop table roles"})
    assert not result["ok"]
