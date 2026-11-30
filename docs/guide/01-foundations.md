# Part 1: Foundations

The modules everything else builds on: configuration, table shapes, the load report, the access rule, the trust checks, the engines and the metric catalog. None of them talks to Slack, Claude or a network.

---

## `engine/askdata/config.py` — settings and profiles

**Why it exists.** The code needs two kinds of configuration, and keeps them apart on purpose:
- **Settings** are secrets and switches (API keys, database connection strings, Slack tokens). They come from environment variables, normally loaded from `.env`. This is the only module that reads the environment, so a secret can't leak in from anywhere else.
- **A profile** is the non-secret description of one deployment: which spreadsheet and tabs to load, the targets, the glossary, which tables free SQL may read. It comes from `profiles/<name>/profile.yaml`.

### Constants
- `DEFAULT_PROFILE = "demo"`: the public profile is the default, so a fresh checkout with no `.env` profile never touches private data.
- `DEFAULT_MODEL = "claude-sonnet-5-5"`: the Claude model for the agent loop, overridable with `ASKDATA_MODEL`.
- `SNOWFLAKE_PREFIX = "SNOWFLAKE_"`: every `.env` key starting with it becomes a Snowflake connection parameter.

### `class Settings` (frozen dataclass)
Fields: `profile`, `profile_dir`, `anthropic_api_key`, `model`, `platform_dsn`, `signals_dsn`, `google_credentials_file`, `slack_bot_token`, `slack_app_token`, `slack_channels`, `slack_users`, `snowflake`.
- `frozen=True` means nothing can change a setting after start-up.
- `slack_channels` / `slack_users` are tuples of IDs: the only channels the bot answers in, and the only people whose DMs it answers.
- `snowflake` is a plain dict (`{"account": ..., "user": ..., "role": ...}`) passed straight to the Snowflake connector, so a new connector option needs no code change, only a new `.env` line.

### `class TabSpec`
How one spreadsheet tab becomes one table: `table` (the table name), `header_row` (1-based row of the column names; the real sheet has titles above the headers), `id_column` (rows where this column is blank are dropped, which removes the ~2,000 pre-filled empty formula rows).

### `class MonthlyTabSpec`
For a sheet kept as one tab per month (the revenue tracker). `sheet_id`, `tab_format` (a `strftime` pattern such as `"%B %Y"` → "November 2026"), `table`, `header_row`, `columns` (table column → header text in the tab, because the tab headers are not usable names) and `months_back` (how many earlier months to load as well; 2 for the private profile, so the whole quarter is there in December).

### `class Profile`
`name`, `sheet_id` (`None` means "this profile has no sheet": the Snowflake demo), `tabs`, `targets` (e.g. `quarter_revenue_usd: 400000`), `sql_allowlist` (source → table → allowed columns, `["*"]` meaning all), `glossary` (text that goes into the system prompt), `refresh_minutes`, `timezone`, `revenue_tab` (a tab to reconcile revenue against), `monthly_tabs`, `internal_clients` (the company's own hiring, kept out of client counts).

### `_optional(env, key) -> str | None`
Returns the value with whitespace trimmed, or `None` when it is missing or blank. This is why `PLATFORM_DSN="  "` counts as "not configured" (tested in `test_config.py::test_blank_values_count_as_missing`).

### `_id_list(env, key) -> tuple[str, ...]`
Splits a comma-separated value (`C123, U456`) into a tuple and drops blanks.

### `load_settings(env=None) -> Settings`
- With no argument it calls `load_dotenv()` and reads `os.environ`. `load_dotenv` does **not** override variables already set, which is how `ASKDATA_PROFILE=demo` in the environment beats the `.env` value (the MCP demo test relies on this).
- Tests pass a plain dict instead, so they never depend on a real `.env`.
- Raises `ValueError` if `ANTHROPIC_API_KEY` is missing: nothing works without it, so it fails at start-up with a message that says where to add it.
- Collects every `SNOWFLAKE_*` key, lower-cases the rest of the name (`SNOWFLAKE_PRIVATE_KEY_FILE` → `private_key_file`).
- `profile_dir` is always `profiles/<profile>`, relative to the working directory. That is why the MCP command in Claude Code uses `uv run --directory <repo>`.

### `load_profile(profile_dir) -> Profile`
Reads `profile.yaml` with `yaml.safe_load` (safe: it can't run code from the file) and builds the dataclasses. Optional keys get defaults (`refresh_minutes` 30, `timezone` UTC, `months_back` 1). `internal_clients` becomes a tuple.

**Used by:** `app.py` (start-up), `export_public.py`, tests. **Tests:** `test_config.py`, `test_config_<company>.py` (private: the private profile's real values).

---

## `engine/askdata/tables.py` — fixed table shapes

The sheet tables (`roles`, `placements`, `staffing_months`, `rpo_months`, `clients`) keep the sheet's own headers. Three groups of tables have fixed shapes defined here instead, so the private profile and the demo produce exactly the same columns and the metrics run on either:
- `SHEET_TABLE_COLUMNS["month_tracker"]`: one row per candidate on a month tab of the revenue tracker: `tab_month` (first day of the tab's month), `status`, `client`, `role_title`, `candidate`, `revenue_usd`, `talent_partner`, `close_date`.
- `PROFILE_TABLE_COLUMNS["internal_clients"]`: one column, `client`. Built from the profile's `internal_clients` list, not from any source.
- `EXTRACT_COLUMNS`: the three tables the private profile pulls from Postgres:
  - `role_pipeline`: one row per platform role, with status group, fee potential, number of final-stage candidates, open vacancies.
  - `stage_events`: one row per candidate pipeline event (`occurred_at`, `stage_name`, `is_final_stage`), so a figure can be rebuilt as of a past date.
  - `client_touches`: one row per client touch from the client-outreach system, with the response and roles opened.

**Used by:** `sources/sheet.py`, `sources/postgres.py`, `profiles/demo/generate.py`, tests that check shapes.

---

## `engine/askdata/load_report.py` — what happened on the last load

### `class LoadReport` (mutable dataclass)
One report shared by every loader (sheet, month tracker, extracts), so the toolbox can turn any load problem into a caveat on exactly the answers it affects.
- `loaded_at`: when the data was last refreshed (shown in every footer's "As of").
- `rows`: table → rows loaded.
- `bad_cells`: table → column → cells that couldn't be read and became NULL (e.g. "n/a" in a money column). A metric that uses that column gets a caveat with the count.
- `reconciliation`: metric → differences found against the sheet's own revenue grid (only filled when there are differences).
- `error`: set when the main load failed. The previous tables stay in place and every answer says the refresh failed.
- `table_errors`: table → why that one table wasn't refreshed (e.g. the month's tracker tab is missing, or a database is down).
- `loading`: true until the first load finishes. Added so the MCP server can answer Claude Code's handshake before the ~40-second first load; answers given meanwhile say the data is still loading.

---

## `engine/askdata/access.py` — the access rule

### `can_see(user, metric) -> bool`
Always returns `True` today. It exists so that restricting something later is a change in one place: every tool already calls it (`get_metric` with the metric name, `run_readonly_sql` with `"sql:<source>"`). The spec asked for this seam. **Test:** `test_access.py`.

---

## `engine/askdata/checks.py` — how much a number can be trusted

Two small pure functions; the toolbox turns their output into caveats.

### Constants
`DIRECTIONAL_DAYS = 60`, `SETTLED_DAYS = 90`, `MIN_HISTORY = 6`, `LOOKBACK = 12`, `SPIKE_FACTOR = 1.5`.

### `freshness_label(period_end, today, freshness) -> str | None`
- Only for metrics marked `freshness: maturing` (today only `conversion_rate`). A rate like "share of roles that got filled" keeps rising for about 90 days because candidates are still in process.
- Under 60 days old → `"directional"`. 60 to 90 days → `"firming"`. Older → `None` (settled).
- Event metrics (revenue, counts) are final once they happen and always return `None`.

### `first_instinct_flag(value, history) -> str | None`
- A surprisingly good number is more often a data problem (a duplicate row, a wrong date) than a record, so it gets a warning instead of a celebration.
- Needs at least 6 earlier months. Looks at the last 12.
- Flags when the value beats every one of those months, or is more than 1.5 times their average. The message gives the record or the average, so the reader can judge.
- Only used for one-month windows of metrics that define `history_sql` (today `revenue`); see `Toolbox._first_instinct`.

**Tests:** `test_checks.py`.

---

## `engine/askdata/store.py` — where metric SQL runs

### `class Engine(Protocol)`
The interface the rest of the code talks to: `dialect` (the sqlglot dialect name), `source_label` (how answers name this data), `query(sql) -> list[dict]`, `loaded_at() -> datetime`. A `Protocol` is structural typing: any class with these members fits, no inheritance needed. This is what lets the same metrics run on DuckDB and Snowflake.

### `column_type(values) -> str`
Picks one SQL type for a column from the Python values in it, because spreadsheet columns have no types. Order matters:
- All `None` → `VARCHAR`.
- `bool` is checked before `int` (in Python `True` is also an int). All bools → `BOOLEAN`; bools mixed with other kinds → `VARCHAR`.
- All ints → `BIGINT`; ints and floats → `DOUBLE`.
- `datetime` before `date` (a datetime is also a date). All datetimes → `TIMESTAMP`; all plain dates → `DATE`.
- Anything mixed → `VARCHAR`.
The Snowflake loader reuses it, because these type names are valid in Snowflake too.

### `class DuckDBEngine`
`dialect = "duckdb"`, `source_label = "loaded data (spreadsheet tabs and database extracts)"`.

- **`__init__(timeout_seconds=15)`**
  - Opens an in-memory DuckDB with `enable_external_access=False` and `lock_configuration=True`. Free SQL runs on this connection, so it must not read files (`.env`!) or the network, and a query must not be able to switch that back on. Found in the second audit: before this, `select read_text('.env')` worked.
  - Creates a `threading.Lock`: the background refresh thread reloads tables while questions are being answered, and DuckDB connections are not safe to share across threads without it.
- **`load_table(name, columns, rows)`**
  - Works out each column's type with `column_type`, turns every value in a text column into a string (mixed columns), then `CREATE OR REPLACE TABLE` and a bulk `executemany` insert, all under the lock.
  - Column and table names are double-quoted, so headers with spaces or capitals work.
  - Updates `_loaded_at`.
- **`query(sql)`**
  - Runs the SQL under the lock and returns a list of dicts (column name → value).
  - Starts a `threading.Timer` that calls `conn.interrupt()` after 15 seconds, so one runaway free-SQL join can't freeze the bot for everyone (the same limit as Postgres). The timer is cancelled in `finally`.
- **`loaded_at()`**: when a table was last loaded.

**Tests:** `test_store.py` (types, reloads, file access refused, runaway query stopped).

---

## `engine/askdata/semantic/catalog.py` — the semantic layer

**Why it exists.** The agent should answer from reviewed definitions, not invent SQL. Each metric in `metrics.yaml` is named, described SQL with typed parameters. The SQL is written once in DuckDB's dialect with `:name` placeholders and translated to each engine's dialect with sqlglot. Parameter values are never pasted into SQL as text: they are checked against their declared type and inserted as typed literals into the parsed SQL tree. That makes SQL injection through a parameter impossible.

### Constants
`SOURCE_DIALECT = "duckdb"`, `PARAM_TYPES = ("date", "int", "enum")`, `REQUIRED_FIELDS` (description, source, unit, kind, freshness, sql).

### `class Param`
`name`, `type` (date/int/enum), `choices` (for enum), `required`.

### `class Metric`
`name`, `description`, `source` (shown in the footer), `sql`, `params`, `unit` (usd/count/pct), `kind` (`scalar`: one row with a `value` column; `rows`: a list), `freshness` (`event` or `maturing`), `history_sql` (monthly values before the window, for the first-instinct check), `caveat` (a standing warning shown with every answer from this metric), `value_row` (for a rows metric: which row holds the headline, e.g. `{service: total}`), `tables` and `columns` (what the SQL reads, filled in at load; used to attach load-problem caveats only to metrics that read the affected table or column).

### `placeholder_names(sql) -> set[str]`
Parses the SQL and returns the names of its `:placeholders`.

### `_tables_and_columns(sql)`
Parses the SQL and returns the tables it reads (leaving out names its own `WITH` clause defines) and every column it mentions.

### `_build_metric(name, raw) -> Metric`
Validates one YAML entry and builds a `Metric`:
- Every required field present; every param type known.
- Every placeholder in `sql` and `history_sql` has a declared param (a typo fails at start-up, by metric name, not at question time).
- SQL that doesn't parse fails with the metric's name.
- Collapses the description's whitespace (YAML `>` blocks) into one line.

### `load_catalog(path) -> dict[str, Metric]`
Reads `metrics.yaml` and builds every metric. A broken metric fails loudly at start-up.

### `_literal(metric, param, value) -> exp.Expression`
Turns one checked Python value into a sqlglot literal: a date becomes `CAST('2026-10-01' AS DATE)`, an int a number literal, an enum a string literal (only if it is one of the choices), `None` becomes `NULL`. Rejects a `datetime` where a date is expected and a `bool` where an int is expected (both are subclasses in Python).

### `_typed_value(metric, param, value) -> object`
Converts a value as a person or model sends it (usually text, `"2026-10-01"`) into the declared Python type, with an error message the model can act on ("needs start as a date written YYYY-MM-DD"). Ints must be whole numbers ≥ 0.

### `metric_args(metric, given) -> dict`
Picks only the params the metric declares from a tool call (which carries every possible field: start, end, months) and converts them. A missing required param raises `ValueError` naming it. Optional params that are missing are left out.

### `headline(metric, rows) -> float | None`
The one number an answer leads with: a scalar metric's `value`; for a rows metric, the `value` on the row `value_row` names (revenue → the `total` row); for a plain list, `None`.

### `render_sql(metric, args, dialect) -> str`
1. Rejects unknown params and missing required ones.
2. Builds a typed literal for each param.
3. Parses the metric SQL (DuckDB dialect), replaces each placeholder node with its literal (`tree.transform`), and prints the tree in the target dialect (`duckdb` or `snowflake`).
The values never pass through string formatting. **Tests:** `test_catalog.py` (validation, injection attempts, every metric renders for Snowflake).

### `catalog_text(catalog) -> str`
The metric list as the model reads it in its system prompt: name, unit, source, description, params, caveat.

---

## `engine/askdata/semantic/metrics.yaml` — the 15 metrics

Each entry has `description`, `source`, `unit`, `kind`, `freshness`, optional `caveat`, `value_row`, `history_sql`, `params` and `sql`. Below, what each one counts and the business rule behind it. "Guarantees" are replacement roles a client gets free when a hire leaves early; they are excluded from role counts because they are not new business.

| Metric | Params | What it returns |
|---|---|---|
| `revenue` | start, end | Rows per service plus `total`. Direct Hire ("contingency", retainers included) on the Closed Date; Staffing = profit per contractor-month, counted in full once the window reaches the month; RPO = monthly fee. Has `history_sql` (monthly totals) for the first-instinct check. Source: the master sheet. |
| `report_revenue` | start, end | Revenue the way the weekly report counts it, from the revenue tracker: rows with status Already Started, Signed Contract, Retainer or Staffing - Current, on month tabs from the start's month to the end's month, with close date ≤ end. No RPO (the tracker has none). Used by the Monday report. |
| `new_clients` | start, end | Clients whose first-ever role (by Request date) is in the window, with the roles they opened. Clients whose first role is marked Reactivated (or Reactivated - On Hold) worked with the firm before the records start, so they are not new. Internal clients excluded. |
| `reactivations` | start, end | Roles marked Reactivated or Reactivated - On Hold in the window, guarantees excluded, each with `category`: `new_role_existing_client` or `reactivated_from_on_hold`. Monthly target 20. |
| `placements_count` | start, end | Placements by Closed Date; only rows marked as a placement event (retainers are revenue, not placements). |
| `new_roles` | start, end | Roles opened in the window, guarantees and internal hiring excluded. |
| `confirmed_final_stages` | end | Revenue of tracker rows with status Pending Offer or Final Stages on the as-of month's tab. Caveat: the tracker keeps only today's statuses, so a past date shows today's view. |
| `revenue_by_month` | start, end | `revenue`'s rules, one row per month and service. |
| `revenue_by_channel` | start, end | Direct Hire and Staffing revenue by the client's acquisition channel (from the client list); unknown clients show as "Undefined" so no revenue disappears. |
| `clients_new_vs_returning` | start, end | Active clients in the window split into new and returning. Internal clients excluded. |
| `conversion_rate` | start, end | % of roles opened in the window that got at least one placement. `maturing`: recent windows read low. Placements aren't linked to roles in the sheet, so "filled" means the same client has a placement for the same role title, closed after the role opened. |
| `pipeline_value` | none | Open roles now, their expected payout, and expected closes at 15 / 25 / 35%. A snapshot of today. |
| `placements_by_talent_partner` | start, end | Placements and Direct Hire revenue per Talent Partner (the sheet's `account_manager` column). |
| `open_roles_by_client` | none | Open roles per client with expected payout. Snapshot. |
| `clients_without_role_in_months` | end, months | Clients whose last role is at least N months old, with lifetime placements and revenue: reactivation call candidates. |

**How to add a metric:** add an entry, write the SQL in DuckDB dialect with `:placeholders` for declared params, add a fixture test in `test_catalog.py` or `test_metrics_wave2.py`, and check `test_every_shipped_metric_translates_to_snowflake` and `test_every_metric_runs_on_generated_data` still pass. Read the table names in the SQL carefully: load-problem caveats are matched on them.
