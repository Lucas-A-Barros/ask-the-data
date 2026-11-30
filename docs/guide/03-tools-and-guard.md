# Part 3: The SQL guard and the Toolbox

The Toolbox is the only way the model touches data. It offers four tools (five on Snowflake profiles), and every one returns a `ToolResult` with its provenance. Free SQL goes through the SQL guard first.

---

## `engine/askdata/sql_guard.py` — the gate for free SQL

**Why.** The database users are already read-only. The guard is the second lock: the query is parsed into a tree with sqlglot and checked **as a tree, never as text**. Tricks like comments, odd spacing, or a write hidden inside a `WITH` clause don't get past it.

**The rules, in the order they run:**
1. Exactly one statement.
2. It is a SELECT (or a UNION / INTERSECT / EXCEPT of SELECTs).
3. No write or admin operation anywhere inside it.
4. No unknown function. Functions sqlglot knows as standard SQL are allowed, plus a short list of harmless dialect ones; everything else is refused.
5. `FROM` takes only tables, subqueries, `unnest` and `generate_series`, and every table is on the allowlist, in an allowed schema.
6. On a restricted table, only its allowed columns, and no `SELECT *`.
7. A row limit is added, or lowered if the query asks for more.

All names are compared in **lower case**: unquoted SQL names are case-insensitive, so `C.email` and `c.email` are the same column.

### Constants
- `ALL_COLUMNS = ["*"]`: the allowlist value for "every column".
- `SAFE_UNTYPED_FUNCTIONS`: `age`, `date_part`, `dateadd`, `epoch`, `iff`, `listagg`, `make_date`, `now`, `strftime`, `string_split`, `to_date`, `to_timestamp`. These are functions sqlglot has no class for that are still plain calculations. A database's own dangerous functions (`pg_read_file`, `table_to_xml`, `ts_stat`, `dblink_*`, `system$*`) are all unknown to sqlglot, so this allowlist is what stops them. An earlier version used a denylist, and the final review found functions it missed.
- `TABLE_FUNCTIONS`: the `generate_series` node types, the only functions allowed as a table.
- `FROM_SOURCES`: `Table`, `Subquery`, `Unnest`, `Lateral`. Anything else in FROM (Snowflake's `table(...)`, `identifier(...)`) is refused, because those reach outside the allowlist.
- `FORBIDDEN_NODE_NAMES` / `FORBIDDEN_NODES`: Insert, Update, Delete, Merge, Create, Alter, Drop, Copy, Command, Set, Into, Truncate, Transaction, Commit, Rollback, Grant. They are looked up by name because sqlglot versions differ slightly.
- `SELECT_ROOTS`, `ALLOWED_SCHEMAS = ("", "public")`.

### `class GuardError(ValueError)`
A refusal, with a message a person (and the model) can act on. Because it is a `ValueError`, the Toolbox catches it and returns it as a caveat, and the model rewrites the query.

### Functions
- **`_parse_single_statement(sql, dialect)`**: refuses an empty query, SQL that doesn't parse, or more than one statement (`select 1; drop table x`).
- **`_check_read_only(tree)`**: the root must be a SELECT-like node, and no forbidden node may appear anywhere in the tree. This catches `with x as (update ... returning 1) select * from x` and `select ... into new_table`.
- **`_check_functions(tree)`**: every `exp.Anonymous` node (a function sqlglot doesn't know) must be in `SAFE_UNTYPED_FUNCTIONS`.
- **`_check_tables(tree, allowlist) -> dict`**
  - Every FROM/JOIN source must be one of `FROM_SOURCES`; a table whose body is a function must be `generate_series`.
  - Names defined by the query's own `WITH` clause are skipped.
  - Every real table must be in an allowed schema, with no catalog prefix, and on the allowlist.
  - Returns alias → real table, all lower case. **One alias can't mean two tables** (`... from candidates c where exists (select 1 from roles c)` is refused), because columns are checked by alias. Found in the second audit.
- **`_check_columns(tree, allowlist, alias_to_table)`**: only does work when the query reads a restricted table.
  - `SELECT *` (or `c.*`) on a restricted table is refused; `count(*)` is fine, because it reveals no values.
  - A prefixed column (`c.email`) must have a prefix that names something in the query (a table, alias, CTE or subquery alias). **An unknown prefix is refused.** This closed the final review's critical finding: `select C.email from candidates c` used to pass, because "C" wasn't found and was treated as unrestricted. The column must also be allowed on its table.
  - An unprefixed column must be allowed on **every** restricted table in the query, because the guard can't tell which table it belongs to. The error tells the model to prefix it.
- **`_apply_limit(tree, row_limit)`**: keeps a smaller numeric LIMIT; otherwise sets `LIMIT row_limit` (200).
- **`guard_sql(sql, allowlist, dialect="postgres", row_limit=200) -> str`**: parses the SQL, lower-cases the allowlist, runs every check, and returns the limited SQL printed in the dialect. It either returns safe SQL or raises `GuardError`.

**Where it is used:** `PostgresSource.query` (Postgres allowlist from the profile) and `Toolbox.run_readonly_sql` for the `data` source (every loaded table, all columns, in the engine's dialect).
**Tests:** `test_sql_guard.py`: around 50 refusal cases, each a real attack shape, plus ordinary queries that must still pass.

---

## `engine/askdata/tools.py` — the Toolbox

**Why.** The model never touches data directly. Every tool returns a `ToolResult`: the numbers plus where they came from, how they were worked out, how fresh they are and what to be careful about. The model writes its answer from these fields and never computes numbers itself. `call()` never raises: any problem, from a bad date to a database timeout, comes back as `ok=False` with a readable reason, so the model can explain it or try something else.

### Constants
- `DATA_SOURCE = "data"`: the name of the engine's tables in tool calls.
- `ROW_LIMIT = 200`.
- `FRIDAY = 4` (Python's weekday number).
- `PARAM_HELP`: what the model is told about each kind of metric param.

### `class ToolResult` (dataclass)
`ok`, `data` (dict), `source`, `how`, `as_of`, `caveats` (list).
- **`to_json()`**: serialises with `default=str`, so dates become "2026-10-01". This JSON is what the model reads.

### `class ExtraTool`
`spec` (a tool definition) and `run` (a function from args to `ToolResult`). It lets a profile add a tool without changing the Toolbox; the Snowflake demo adds `search_roles` this way.

### `class ToolInputError(ValueError)`
The model passed something unusable; the message says what to send instead.

### Date helpers
- **`most_recent_friday(today)`**: the Friday that closes the last reported week (today itself, if today is a Friday).
- **`week_bounds(as_of)`**: Monday and Sunday of the week containing `as_of`.
- **`quarter_start(d)`**: the first day of `d`'s calendar quarter.
- **`_parse_date(text, label)`**: a date or ISO text → `date`, or a `ToolInputError` saying how to write it.

### Small helpers
- **`unique(items)`**: removes duplicates and keeps the order. Used for caveats and sources, so each prints once. There used to be two copies; the second audit merged them.
- **`_to_go(target, done)`**: how far from a target, never below 0. Worked out here so the model never subtracts.

### `class Toolbox`
**`__init__(profile, catalog, engine, sources, load_report, today, extra=None, now=...)`**
- `load_report` is a **function** that returns the current report, so a background refresh is picked up at once.
- `today` and `now` are functions too, so tests can freeze the date.
- `zone` is the profile's timezone, used to show load times.

**`get_metric(name, args, user="") -> ToolResult`**
1. Unknown name → `ok=False`, with up to three close matches from `difflib` ("Did you mean: revenue?") and the full list.
2. Access check (`can_see`).
3. `metric_args` picks and types the params the metric declares; a bad value comes back as a caveat. It also refuses a start date after the end date.
4. Renders the SQL for the engine's dialect, runs it, and works out the headline value with `headline`.
5. Returns `data = {"rows": ..., "value": ...}`, `source` = the metric's source, `how` = the description plus the date window, `as_of` = the end date plus when the data was refreshed, and `caveats` from `_metric_caveats`.

**`_refreshed_text()`**: "data refreshed 2026-11-27 19:48", in the profile's timezone.

**`_metric_caveats(metric, args, value) -> list[str]`**, in this order:
1. The freshness label for maturing metrics ("Directional: ... will still move").
2. The first-instinct flag (see below).
3. If the last refresh failed: "uses the data from the refresh before it".
4. For each table the metric reads: that table's load error, and any unreadable cells in columns this metric uses.
5. Reconciliation differences for this metric.
6. Data older than twice `refresh_minutes`: "The data is N minutes old." The demo sets a week, because its data is loaded by hand.
7. The metric's own standing caveat.

**`_first_instinct(metric, args, value)`**: only for one-calendar-month windows of metrics with `history_sql` (longer windows aren't comparable month to month). It runs the history SQL with the same args and calls `first_instinct_flag`.

**`_figure(name, args, user)`**: one Monday figure. If no metric of that name exists it returns `ok=False` with "is not available: no metric defines it". That is the projected-closures case: it is the report author's own judgement, so it will never be a metric.

**`monday_report(as_of=None, user="") -> ToolResult`**
- `as_of` defaults to the most recent Friday.
- It computes five figures:
  1. **Revenue quarter to date** from `report_revenue` (the revenue tracker, as the weekly report reads it).
  2. **Confirmed final stages** as of the Friday.
  3. **Projected closures**: always "not available".
  4. **Reactivations** month to date, with the rows and their category.
  5. **New clients** over the whole Monday-to-Sunday week, not only up to the Friday, because the report counts the full week.
- It also works out the percent of target and the amount to go for revenue and reactivations, so the model never does arithmetic.
- `ok` is true when revenue came back. `source` combines the sources of the figures that worked, and the caveats of all five are collected, each once.

**`_data_tables()`**: the loaded tables and their columns, read from `information_schema.columns` for the current schema, lower-cased. The same query works on DuckDB and Snowflake; Snowflake keeps names upper-case and also lists its system views, which the schema filter removes.

**`_source_names()`**: `["metrics", "data", <each Postgres source>]`.

**`describe_schema(source)`**
- `"metrics"`: the catalog text.
- `"data"`: the loaded tables.
- A database name: its allowlist, with a caveat explaining `["*"]`.
- Anything else: the list of valid names.

**`run_readonly_sql(source, sql, user="")`**
1. Checks the source exists and runs the access check.
2. For `data`: the allowlist is every loaded table with all columns. It runs the guard in the engine's dialect, then the engine.
3. For a database: `PostgresSource.query`, which guards with that database's column allowlist.
4. A guard refusal comes back as a caveat.
5. A result always carries "Free SQL, not a reviewed metric: check the query before relying on the number", and a note when the 200-row limit was hit. The SQL is echoed back in `data["sql"]` so the answer can show it. The number check ignores that echo, so a number the model typed into its own SQL doesn't count as a source.

**`_param_properties()`**: one input field per kind of param the catalog uses: dates as strings, ints with a minimum of 0, enums with their choices. The `get_metric` tool schema stays in step with `metrics.yaml` automatically.

**`specs() -> list[dict]`**: the tool definitions in the Anthropic API format.
- `get_metric`: `name` is an enum of every metric, plus the param fields.
- `monday_report`: an optional `as_of`.
- `describe_schema`: `source` is an enum.
- `run_readonly_sql`: `source` enum and `sql`.
- The descriptions tell the model when to use each tool (metrics first, free SQL as the fallback). Extra tools are appended.

**`call(name, args, user) -> ToolResult`**: what the agent loop and the MCP server use.
1. An unknown tool, or missing required arguments → `ok=False`.
2. If the tool reads loaded data and the first load hasn't finished (`load_report().loading`), it returns "The data is still loading after start-up". This lets the MCP server answer at once.
3. It dispatches to the right method. Any exception becomes `ok=False` with the error type and message, so `call` never raises.

**Tests:** `test_tools.py` (40 tests: each tool, caveats, the Monday report, loading, errors), `test_mcp_server.py`.
