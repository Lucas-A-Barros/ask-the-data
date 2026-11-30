"""The MCP front end: the same tools as Slack, for Claude apps (Claude Code, Claude Desktop).

The Claude app is the agent here: it decides which tool to call and writes the
answer. This server only exposes the toolbox, so every number still comes from
a ToolResult with its source, how, as-of and caveats. Each tool is marked
read-only, which MCP clients can show and rely on.

Runs over stdio: the Claude app starts it as a subprocess. Logs go to stderr,
because stdout carries the protocol.

Run:  python -m uv run python -m askdata.mcp_server
Add to Claude Code:  claude mcp add ask-the-data -- python -m uv run python -m askdata.mcp_server
"""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from askdata.tools import Toolbox

SERVER_NAME = "ask-the-data"
MCP_USER = "mcp"  # the access rule sees MCP calls as this user
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)


def build_server(box: Toolbox) -> MCPServer:
    """An MCP server whose tools are the toolbox's, with the toolbox's descriptions."""
    server = MCPServer(SERVER_NAME, instructions=(
        "Read-only business data. Prefer get_metric or monday_report; use run_readonly_sql only when no "
        "metric fits. Every result says its source, how it was worked out, its as-of date and caveats: "
        "pass the caveats on, and do no arithmetic of your own on the numbers."))
    descriptions = {spec["name"]: spec["description"] for spec in box.specs()}

    def get_metric(name: str, start: str | None = None, end: str | None = None, months: int | None = None) -> str:
        """name: a metric from describe_schema('metrics'); start and end: YYYY-MM-DD, inclusive;
        months: only for metrics that take a number of months. Pass only what the metric lists."""
        args = {"name": name, "start": start, "end": end, "months": months}
        return box.call("get_metric", args, MCP_USER).to_json()

    def monday_report(as_of: str | None = None) -> str:
        """as_of: the Friday to report on, YYYY-MM-DD; leave it out for the most recent Friday."""
        return box.call("monday_report", {"as_of": as_of}, MCP_USER).to_json()

    def describe_schema(source: str) -> str:
        """source: 'metrics', 'data', or a database name."""
        return box.call("describe_schema", {"source": source}, MCP_USER).to_json()

    def run_readonly_sql(source: str, sql: str) -> str:
        """source: 'data' or a database name; sql: one SELECT statement."""
        return box.call("run_readonly_sql", {"source": source, "sql": sql}, MCP_USER).to_json()

    def search_roles(query: str, limit: int = 5) -> str:
        """query: what the roles are about; limit: 1 to 20."""
        return box.call("search_roles", {"query": query, "limit": limit}, MCP_USER).to_json()

    # A profile's extra tools need a wrapper here; a missing one fails at start-up, not silently.
    extra_wrappers = {"search_roles": search_roles}
    functions = [get_metric, monday_report, describe_schema, run_readonly_sql]
    functions += [extra_wrappers[name] for name in box.extra]
    for function in functions:
        server.add_tool(function, name=function.__name__, description=descriptions[function.__name__],
                        annotations=READ_ONLY)
    return server


def main() -> None:
    import logging
    import sys

    from askdata.app import build_toolbox
    from askdata.config import load_settings

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    build_server(build_toolbox(load_settings())).run("stdio")


if __name__ == "__main__":
    main()
