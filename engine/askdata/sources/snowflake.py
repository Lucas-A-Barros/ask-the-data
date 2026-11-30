"""The Snowflake engine and the role search tool, for profiles whose data lives in Snowflake.

Snowflake stores unquoted names in upper case; the metric SQL uses lower-case
names, which Snowflake resolves the same way. Column keys come back lower-cased
so the rest of the code sees the same rows it gets from DuckDB.

Read-only is enforced by Snowflake itself: the role in .env can only SELECT, and the
session drops secondary roles so no other granted role can add write rights.
"""

import re
import time
from datetime import datetime

import snowflake.connector
from snowflake.connector import DictCursor

from askdata.tools import ExtraTool, ToolResult, unique

SEARCHED = "(role_title, description)"
MAX_WORDS = 8
SNIPPET_CHARS = 300


LOAD_TIME_TTL_SECONDS = 600  # the demo data only changes when the loader runs, so ten minutes is fresh enough


class SnowflakeEngine:
    dialect = "snowflake"
    source_label = "Snowflake tables"

    def __init__(self, conn_params: dict[str, str], timeout_seconds: int = 15) -> None:
        self._loaded_at: datetime | None = None
        self._checked = 0.0
        self._conn = snowflake.connector.connect(
            **conn_params, client_session_keep_alive=True,
            session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": timeout_seconds})
        # New users get every granted role as a secondary role, and secondary roles
        # authorize writes: keep only the role from .env.
        self._conn.cursor().execute("use secondary roles none")

    def query(self, sql: str, params: tuple | None = None) -> list[dict[str, object]]:
        with self._conn.cursor(DictCursor) as cursor:
            cursor.execute(sql, params)
            return [{key.lower(): value for key, value in row.items()} for row in cursor.fetchall()]

    def loaded_at(self) -> datetime:
        # Every tool result shows the load time; asking Snowflake each time would add a round trip per call.
        if self._loaded_at is None or time.monotonic() - self._checked > LOAD_TIME_TTL_SECONDS:
            value = self.query("select max(loaded_at) as loaded_at from _load_log")[0]["loaded_at"]
            if value is None:
                raise RuntimeError("The demo data has no load time yet: run profiles/demo/load_snowflake.py.")
            self._loaded_at, self._checked = value, time.monotonic()
        return self._loaded_at


def search_roles_tool(engine: SnowflakeEngine) -> ExtraTool:
    """Keyword search with Snowflake's SEARCH() function.

    shortcut: whole-word matches, no meaning; Cortex Search is the upgrade once the account is paid
    (trial accounts cannot run any Cortex AI function).
    """
    spec = {
        "name": "search_roles",
        "description": ("Find roles by what the job is about: a keyword search over role titles and "
                        "descriptions. It matches whole words only, so use the words a job description would "
                        "contain ('data engineer pipelines', not 'data engineering'). Roles that match more of "
                        "the words come first. Use get_metric or run_readonly_sql with the role ids or clients "
                        "it returns for any numbers."),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What the roles are about, in plain words."},
                "limit": {"type": "integer", "description": "How many roles to return (1 to 20, default 5)."},
            },
            "required": ["query"],
        },
    }

    def run(args: dict) -> ToolResult:
        question = str(args.get("query") or "").strip()
        words = unique(re.findall(r"\w+", question.lower()))[:MAX_WORDS]
        if not words:
            return ToolResult(ok=False, caveats=["Say what the roles are about, for example 'data engineer'."])
        limit = min(max(int(args.get("limit") or 5), 1), 20)
        matched = " + ".join([f"iff(search({SEARCHED}, %s), 1, 0)"] * len(words))
        # The words are bound values, never SQL text; limit is an int we clamped.
        rows = engine.query(
            f"select role_id, client, role_title, description, {matched} as matched_words from roles"
            f" where search({SEARCHED}, %s) order by matched_words desc, request_date desc limit {limit}",
            (*words, " ".join(words)))
        found = [{"role_id": row["role_id"], "client": row["client"], "role_title": row["role_title"],
                  "snippet": (row["description"] or "")[:SNIPPET_CHARS], "matched_words": row["matched_words"]}
                 for row in rows]
        return ToolResult(ok=True, data={"rows": found}, source="Snowflake keyword search (synthetic data)",
                          how=(f"Roles whose title or description contain any of: {', '.join(words)}; "
                               f"most words matched first, top {limit}."),
                          caveats=["Keyword match, not meaning: a role worded differently can be missed."])

    return ExtraTool(spec=spec, run=run)
