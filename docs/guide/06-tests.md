# Part 6: The tests

About 330 unit tests that need no keys or network, plus live tests and evals that need `.env`. The test names are written as sentences, so the list below doubles as a specification. Each section says what the file pins, the fakes it uses, and anything a name doesn't make obvious.

## How to run them

| Command | What runs | Needs |
|---|---|---|
| `python -m uv run pytest -q` | All unit tests (`live` and `snowflake` deselected by `pyproject.toml`) | Nothing |
| `python -m uv run pytest -m live -q` | Live tests and evals on the real sheet, Postgres and Claude | `.env` with the Google, DSN and Anthropic settings |
| `python -m uv run pytest -m live tests/evals/test_golden_metrics.py -rx` | The golden set against the real data, with each known miss's reason | `GOOGLE_CREDENTIALS_FILE` |
| `python -m uv run pytest -m live tests/evals/test_golden_agent_<company>.py` | The agent eval with the real model (costs a few cents) | `ANTHROPIC_API_KEY` plus data |
| `python -m uv run pytest -m snowflake -q` | The Snowflake demo tests and the MCP round trip | `SNOWFLAKE_*` settings, demo loaded |

Where `uv` isn't on PATH, run it as `python -m uv`. CI runs the first row on every push.

## Shared helpers

- **`tests/fixtures.py`**: small hand-made data whose totals are easy to check by eye: `ROLES`, `PLACEMENTS`, `STAFFING`, `RPO`, `CLIENTS`, `TRACKER`, with their column lists. **`tiny_engine()`** loads them all, plus an empty `internal_clients`, into a fresh `DuckDBEngine`. Most metric and tool tests start from it.
- **`tests/evals/golden.py`**
  - **`load_cases(path)`**: reads `golden.yaml` and fails on a missing field or a repeated id.
  - **`pick_number(rows, pick)`**: finds the checked number in a metric's rows. A pick is one of three forms:
    - `count_rows`: how many rows came back;
    - `match` + `field`: that field of the row that matches;
    - `field`: that field of the first row.
  - **`within(actual, expected, tolerance_pct)`**: whether the value is inside the tolerance.
- **`tests/evals/conftest.py`**: `catalog` (the metric catalog) and `eval_engine` (the real sheet loaded once per run) fixtures.

---

## The engine

### `test_access.py`
- `test_everyone_sees_everything_for_now`: pins the seam until a real rule exists.

### `test_config.py`
- defaults (demo profile, Sonnet model), the profile folder follows the name, the API key is required, blank values count as missing, Snowflake settings lose their prefix, the Slack allowlists are comma-separated and default to empty.

### `test_config_<company>.py` (private)
- the private profile's targets and tabs, the tracker spec, that the extract files name known tables and sources, that the golden file is well formed (33 cases).

### `test_store.py`
- dict rows, NULLs, mixed int/float columns summable, mixed text kept as text, reloads replace, empty tables, `loaded_at`.
- `test_queries_cannot_reach_files_or_reopen_access`: `read_text`, `glob` and `SET enable_external_access` are all refused (the second audit's critical fix).
- `test_a_runaway_query_is_stopped`: the 15-second interrupt.

### `test_checks.py`
- freshness boundaries at 60 and 90 days, events never labelled, a future period is directional.
- first-instinct flags a record and a 1.5× spike, not a normal value, not with under 6 months of history, and looks only at the last 12 months; the message tells people to check.

### `test_catalog.py` (28 tests)
- **Rendering:** typed literals, a missing param, text where a date is expected, an enum value outside its choices, every shipped metric translating to Snowflake SQL.
- **Revenue rules:** split by service with a total; staffing counted in its service month; as of a date inside a month; an empty window gives 0, not NULL; the history SQL.
- **Clients and roles:** first role marked Reactivated → not new; the same for Reactivated - On Hold; reactivations exclude guarantees, split by category and read the flag loosely; new clients counted once; guarantees and internal hiring excluded from new roles.
- **Tracker revenue:** `report_revenue` adds the right statuses and respects close dates.
- **Placements:** a retainer is revenue but not a placement.
- **Catalog loading:** a broken metric is named; a placeholder with no param is refused; the catalog text lists names, descriptions and params.
- **Args and headlines:** `metric_args` converts and explains; snapshots take no args; headline values; each metric knows its tables and columns.

### `test_metrics_wave2.py` (12 tests)
- one test per second-wave metric on the fixtures: revenue by month, by channel (no RPO, unknown clients become "Undefined"), new vs returning clients (they add up; a guarantee-only client isn't active), conversion (later placement of the same title, NULL with no roles, a maturing label), pipeline value (three close rates), placements by Talent Partner, open roles by client, clients without a role in N months.

---

## The data sources

### `test_google_auth.py`
- the token path, the OAuth client with and without a saved login, the service account, an unknown file refused.

### `test_sheet.py` (18 tests). Fake: `FakeSheets`, which returns canned tab values or a 503 error.
- **Cleaning:** blank formula rows dropped, short rows padded, long rows cut, empty text becomes NULL, blank-header columns dropped, money text read, every date style converted, a bad date becomes NULL and is counted, month names become numbers, a missing header row fails clearly.
- **Refresh:** loads every tab and counts bad cells, loads `internal_clients`, keeps old data on an API error, says when credentials are missing, reconciles when the profile names a revenue tab.
- **Reconciliation:** clean when every month matches, reports only the months that differ, says when a section or year is missing.

### `test_monthly_tabs.py`
- tab names for this month and last (and across a year end), tracker rows keep candidates and drop headers and totals, a missing column fails clearly, refresh loads the tabs that exist, a failing tracker doesn't fail the whole refresh, confirmed final stages add Pending Offer and Final Stages, and read the as-of month's tab.
- The fixture rows are invented.

### `test_postgres.py`. Fake: a connection object that records statements and returns canned rows.
- refused SQL never reaches the database; queries run read-only with a timeout and a limit; every query is logged, refused and failed ones too; trusted queries skip the allowlist but stay read-only; database types become plain; `describe` lists the allowlist.

### `test_extracts.py`. Fake: `FakeSource`, with canned rows per table or failing.
- each extract becomes a table with exactly its columns; the source line picks the database; timestamps become local time, while plain dates aren't shifted; one database down doesn't stop the others; a failed extract keeps the previous table; a missing column is an error, not a table; an unconfigured source is an error; an empty result still creates the table.

### `test_postgres_live.py`, `test_sheet_live.py` (live, private)
- a real count works; a write is refused by the guard **and** by the database itself; every tab loads with real rows; revenue matches the Revenue tab.

### `test_snowflake.py`. Fakes: `FakeSnowflake` (an engine) and `FakeConnection` (a connector).
- search rows are short and name their source, accented words stay whole, a missing description is survived, the limit and word count stay sensible, a question with no words is refused.
- the load time is read once then cached; an empty `_load_log` says to run the loader; the session drops secondary roles.
- a profile without a sheet runs on Snowflake with the search tool and names its data "Snowflake tables", and needs the Snowflake settings.

### `test_snowflake_demo.py` (snowflake)
- every metric runs on Snowflake, the demo golden cases through the toolbox, free SQL sees lower-case table names, search finds Data Engineer roles first.
- the agent session has no secondary roles and a delete is refused; the reader role can't create tables.

---

## Tools and the guard

### `test_sql_guard.py`
- **`test_guard_refuses`** is parametrised with about 45 attack shapes:
  - writes, multiple statements, a write inside a CTE;
  - tables not on the allowlist, restricted columns through aliases, `SELECT *`;
  - hidden subqueries, a reused alias;
  - `pg_read_file`, `pg_sleep`, `SELECT INTO`, `COPY`, `SET`, empty or non-SQL text;
  - the case tricks (`C.email`, `Candidates.email`, `max(CANDIDATES.email)`), an unknown prefix;
  - `table_to_xml`, `query_to_xml_and_xmlschema`, `database_to_xml`, `ts_stat`, `current_setting`, `dblink_connect`, `pg_stat_get_activity` (in FROM and in LATERAL).
- **`test_guard_refuses_on_snowflake`**: `identifier(...)`, `table(identifier(...))`, `system$wait`, `system$cancel_all_queries`.
- **`test_guard_still_allows_ordinary_queries`**: a mixed-case join, `generate_series`, `unnest`, DuckDB date helpers, Snowflake `iff` / `dateadd`, subqueries.
- **Plus:** the row limit added, lowered or kept; CTE joins with allowed columns; unions and aggregates; `count(*)` on a restricted table; an unprefixed column in a join with a restricted table refused; error messages name the table and say "only SELECT".

### `test_tools.py` (40 tests). Fixture: `make_box()`, a Toolbox on `tiny_engine` with a fake Postgres source that never connects and a frozen clock.
- **get_metric:** value / source / how / as-of; the refresh time; scalar values; unknown names suggest close ones; a bad date is a result, not a crash; start after end refused.
- **Caveats:** a stale or failed refresh; unreadable cells only for tables the metric reads; a table that failed to refresh; reconciliation problems; the metric's own caveat; the first-instinct flag on a record month.
- **Loading:** while the first load runs, the data tools say so but the catalog is still there.
- **Snapshots and months:** snapshots ignore dates and are as of now; the `months` param works, is explained when missing, and is in the tool definition.
- **Errors and access:** an internal fault isn't blamed on the arguments; a missing required argument is named; the access rule is consulted.
- **Monday report:** shape and dates; the numbers (tracker revenue 800 as of Oct 23 on the fixtures); defaults to the last Friday; names the missing figures; final stages from the tracker.
- **describe_schema / run_readonly_sql:** describe metrics, a database, the loaded data, an unknown source; a readable refusal; free SQL on the loaded data, guarded too.
- **Plumbing:** `call` never raises; results serialise to JSON; specs are valid tool definitions; the date helpers; ToolResult defaults.

---

## Agent, answers, wiring and front ends

### `test_answer.py` (17 tests)
- **Reading numbers:** money, percent and suffixes; skips dates, years and week labels.
- **Grounding:** formats and rounding; list lengths ground counts; numbers in caveats are grounded; targets are always allowed; the model's own arithmetic is caught; numbers the model wrote itself (echoed SQL, failed-call caveats) don't ground; an answer without numbers is fine.
- **The footer:** comes from the results; the warning goes first and failed tools are skipped; free SQL shows the query; sources are listed once; a schema lookup alone, or no results, gives no footer.
- **The prompt:** the engine prompt names no profile-specific terms; the prompt has the rules and the catalog.

### `test_agent.py` (11 tests). Fake: `FakeClient`, which replays scripted model replies and records each request. Helpers `tool_use(...)`, `text(...)`, `ask(...)`.
- the loop runs a tool then answers; the tool result goes back to the model; a tool error goes back to the model rather than up; an ungrounded number triggers one retry, then a warning; a corrected answer has no warning; a question nothing covers makes no number claims; the turn limit stops the loop; a refusal is answered plainly; history comes before the question; the request carries the tools and the fallback; every tool call in one turn is answered in one message.

### `test_app.py`. Helpers: `_settings` (a temporary profile folder) and `_fake_loaders` (replace `refresh` and `load_extracts`).
- the sheet loads before the extracts; with the refresh thread the toolbox is ready before the data; only configured databases become sources; the assistant writes today's date into the prompt; a second load replaces the report; an unexpected failure becomes the report; a failed sheet refresh keeps the old load time.

### `test_slack_app.py` (19 tests). Fakes: a stand-in assistant and a fake Slack client that records posts and reactions.
- mentions stripped; history alternates, drops footers, keeps the last ten turns, starts with a question, skips empty messages; bold converted.
- the answer comes with its footer; the question reaches the agent without the mention; an exception is survived; no double period in errors; an empty question gets a hint; each question (and each failure) is logged.
- a new question is answered in a thread under it; a follow-up reads the thread without the current message; a long thread is read to the end (paging).
- only listed channels and listed people get answers; a mention outside the list gets no reply at all.

### `test_mcp_server.py`. Helpers: `_tools(server)` and `_call(server, name, args)` drive the MCP server in-process.
- exactly the toolbox's tools; inputs match the toolbox definitions (the contract test); descriptions come from the toolbox; the demo search tool is offered; an extra tool without a wrapper fails loudly; every tool is marked read-only; get_metric returns the ToolResult JSON; a metric without a start date can be called; monday_report and describe_schema work; free SQL is still guarded.

### `test_mcp_demo.py` (snowflake)
- a real stdio client starts `python -m askdata.mcp_server` on the demo and calls `monday_report` and `search_roles`.

---

## Profiles and scripts

### `test_generate.py`
- the same seed gives the same data; shapes equal the private tables; referential integrity; the data looks like a recruiting business (client counts, skew, conversion and guarantee rates, 15 contractors, 3 RPO clients); every metric runs; the golden figures computed in Python match the metric SQL; no real client names (skips when the private list isn't on the machine).

### `test_load_snowflake.py`. Fake: `FakeCursor`, which records SQL and can fail on one table.
- a failed load leaves the live tables alone; a good load swaps every table, then records the time.

### `test_export_public.py` (not exported)
- only the engine and demo are copied; private and git-ignored files stay behind; a denylisted name is reported; tokens, connection strings, the company name and private keys are caught; code that only names a token prefix isn't a leak; names match whole words in any case.

### `tests/evals/test_golden_helpers.py`
- the pick forms, exact counts, the dollar tolerance, real dates and unique ids, duplicates refused.

### `tests/evals/test_golden_metrics.py` (live)
- `test_golden_case`, parametrised over every case in the profile's `golden.yaml`. A case with `xfail_reason` is an expected failure; if one starts passing, pytest reports XPASS and the reason can go.

### `tests/evals/test_golden_agent_<company>.py` (live, private, costs a few cents)
- the reported number appears in the agent's answer (revenue as of Nov 13, new clients, reactivations, final stages, projected); "Monday numbers" uses the report tool; a question no data covers (NPS) gets no numbers.
