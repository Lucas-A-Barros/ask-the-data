# Part 2: Data sources

How data gets into the engine. The private profile reads a Google Sheet (the master sheet and the revenue tracker) and two Postgres databases (the operations platform and a client-outreach database). The public demo reads Snowflake. All of it is read-only.

---

## `engine/askdata/sources/google_auth.py` — read-only Google login

**Why.** The agent reads the sheet with the narrowest permission Google offers, `spreadsheets.readonly`. Where an organisation blocks service-account keys, the code also supports reading as a named user through a one-time OAuth login.

- `SHEETS_SCOPE`: the read-only scope. Nothing in the code can ask for more.
- **`token_path(credentials_file) -> Path`**: where a person's saved login lives: next to the client file, with `-token` added (`client_secret.json` → `client_secret-token.json`). Both files are git-ignored (`*credentials*.json`, `*-token.json`, `client_secret*.json`).
- **`google_credentials(credentials_file)`**
  - Opens the JSON file and decides what kind it is:
    - `"type": "service_account"` → a robot account the sheet is shared with.
    - An `"installed"` key → an OAuth desktop client; it loads the saved token. If none exists, it raises `ValueError` telling you to run `scripts/google_login.py`.
  - Anything else raises a clear error.
- **`build_service(credentials_file)`**: a Google Sheets v4 client. `cache_discovery=False` avoids a noisy warning and a file cache.

**Tests:** `test_google_auth.py` (both file kinds, the missing-login message, the token path).

---

## `engine/askdata/sources/cells.py` — the one place cells are cleaned

**Why.** The spreadsheet is the messy part of the system. Every cleaning rule lives here, so a strange cell has one place to be fixed.

What it handles:
1. The header is on the row the profile names (tabs have a title block above it).
2. Rows whose id cell is blank are dropped (tabs carry ~2,000 pre-filled empty rows).
3. Short rows are padded; cells past the header are cut.
4. Dates arrive as Sheets serial numbers and become real dates.
5. Money written as text ("n/a", "$1,200") becomes a number, or NULL if it can't be read, and each such NULL is counted.
6. Month names ("August") become month numbers.

A column's **name** decides how it is cleaned:
- dates: `*_date`, `date_*`, `bill_start`, `bill_end`;
- money: `*_usd`, `usd_revenue`, `profit`.

### Constants
`SHEETS_EPOCH = date(1899, 12, 30)` (serial number 0 in Google Sheets), `MONTH_NUMBERS` ("january" → 1 ...), `MONEY_COLUMNS`, `DATE_COLUMNS`.

### Functions
- **`is_blank(value)`**: `None`, or a string of only spaces.
- **`_is_date_column(name)`** / **`_is_money_column(name)`**: the naming rules above.
- **`_to_date(value)`**
  - A serial number → `SHEETS_EPOCH + days`. A `datetime` → its date. A `date` → itself. Otherwise it tries the first 10 characters as an ISO date.
  - Returns `None` when it can't read the value. A `bool` is refused, because `True` would otherwise count as serial number 1.
- **`_to_money(value)`**: a number → float; text → strip `$` and `,`, then float; `None` if it still can't be read. Refuses bools for the same reason.
- **`_clean_cell(column, value) -> (value, unreadable)`**
  - A blank cell becomes `None` and doesn't count as unreadable.
  - Date and money columns are converted; a failed conversion returns `(None, True)`, so it gets counted.
  - A text month name in the `month` column becomes its number.
  - Anything else is kept as is.
- **`rows_from_values(values, spec) -> (columns, rows, bad)`**
  - Reads the header at `spec.header_row` and keeps only columns that have a name, remembering where each one sits.
  - Raises if the header row or the id column is missing; the loader turns that into a load error.
  - Skips rows whose id cell is blank, cleans every cell and counts unreadable ones per column.
  - Returns the column names, the row tuples and the count of unreadable cells per column (which becomes `LoadReport.bad_cells`).
- **`tracker_rows(values, spec, tab_month) -> (rows, bad)`**: one month-tracker tab into `month_tracker` rows.
  - Renames the tab's headers (e.g. "Account manager") to table column names (`talent_partner`) using `spec.columns`. Unmapped headers get an empty name and drop out.
  - Reuses `rows_from_values`, with `client` as the id column, so the usual cleaning applies: `revenue_usd` is money, `close_date` is a date.
  - Keeps only rows with a status. Section titles ("Final Stages"), blank lines and the totals row drop out.
  - Trims text, adds `tab_month` (the first day of the tab's month) and orders the values like `SHEET_TABLE_COLUMNS["month_tracker"]`.

**Tests:** `test_sheet.py` (cleaning rules, blank rows, money and dates), `test_monthly_tabs.py` (tracker tabs).

---

## `engine/askdata/sources/sheet.py` — loading the spreadsheet

One refresh:
1. Reads every raw-data tab the profile names and cleans it. **All tabs are read before any is loaded**, so a failure halfway leaves the old tables untouched instead of a mix of old and new.
2. Loads the `internal_clients` table from the profile.
3. Loads the month trackers.
4. Checks the revenue metric against the sheet's own revenue grid.

Everything that went wrong goes into the `LoadReport`.

- **`fetch_tab(service, sheet_id, tab) -> list[list]`**
  - Every cell of one tab, as raw values: `UNFORMATTED_VALUE` keeps numbers as numbers, and `SERIAL_NUMBER` delivers dates as serial numbers.
  - The tab name is wrapped in single quotes, with inner quotes doubled, so names with spaces or apostrophes work.
- **`refresh(engine, profile, settings, catalog, service=None) -> LoadReport`**
  - Builds the Sheets client unless a test passes a fake one.
  - Returns a report with `error` set, and leaves the tables untouched, if the credentials file is missing, the connection fails, or any tab fails to read.
  - Otherwise it loads every table, records rows and bad cells, then loads `internal_clients` (this table always exists, even empty, because the metrics refer to it).
  - Then it loads the month trackers and stamps `loaded_at`.
  - If the profile names a `revenue_tab`, it reconciles and records any differences.
- **`_today(zone)`**: today in the profile's timezone, not the server's.
- **`month_tab_names(today, tab_format, months_back)`**: `(first day of month, tab name)` for this month and the `months_back` months before it, newest first. It steps back across year boundaries correctly; tested for December → January.
- **`_load_monthly_tabs(engine, service, spec, today, report)`**
  - Reads each month's tab.
  - A missing **current** tab is reported as a `table_errors` entry; a missing older tab is silently skipped (the tracker may not go back that far).
  - If no rows at all could be read, it keeps the previous table.

**Tests:** `test_sheet.py`, `test_monthly_tabs.py`, `test_sheet_live.py` (the real sheet, marked live and private).

---

## `engine/askdata/sources/reconcile.py` — revenue against the sheet's own grid

**Why.** The sheet has a "Revenue" tab with monthly totals per service. Comparing the metric with it at every load means a wrong metric (or a broken sheet formula) shows up at load time as a caveat, not silently in an answer.

- `REVENUE_SECTIONS`: section titles → service names. It includes "contigency", the sheet's own spelling.
- `TOLERANCE_USD = 1.0`: rounding differences don't count.
- **`_number(value)`**: a numeric cell → float; blank or text → 0.
- **`_grid_by_service(values, year)`**: walks the grid. A section title row sets the service; the "Month" row says which column holds the wanted year; each month-name row then gives that month's value. Returns service → month → value.
- **`_agent_month(engine, revenue, year, month)`**: runs the revenue metric for one calendar month and returns service → value.
- **`reconcile_revenue(engine, catalog, values, year) -> list[str]`**: compares all 12 months for each service and returns one message per month and service that differ by more than $1, plus a message for each section the grid lacks. An empty list means they agree.

**Tests:** in `test_sheet.py`.

---

## `engine/askdata/sources/postgres.py` — read-only Postgres and the extracts

**Three locks keep it read-only:**
1. The database user has read-only rights (set up outside the code).
2. Every query runs in a transaction marked `READ ONLY`, with a time limit.
3. Free SQL goes through `sql_guard` first. Only SQL files that ship with the repo may skip the allowlist.

Every query, refused or not, is appended to `logs/queries.jsonl` as one JSON line.

### Constants
`SOURCE_LINE_PREFIX = "-- source:"`, `QUERY_TIMEOUT_MS = 15000` (free SQL), `TRUSTED_TIMEOUT_MS = 60000` (the repo's own extracts read more).

### `_plain(value)`
`Decimal` → float, `UUID` → str, so results serialise to JSON and DuckDB accepts them.

### `class PostgresSource`
- **`__init__(name, dsn, allowlist, log_path, connect=psycopg.connect)`**: `connect` can be replaced so tests run without a database.
- **`query(sql)`**: free SQL. Runs `guard_sql` with this source's allowlist (refusals are logged and re-raised as `GuardError`, a `ValueError`), then `_run` with the 15-second limit.
- **`query_trusted(sql)`**: SQL that ships with the repo (the extracts). No allowlist or row limit, but still a read-only transaction.
- **`describe()`**: the allowlist, which is what `describe_schema` shows for this source.
- **`_run(sql, timeout_ms)`**
  - Opens a connection and runs `SET TRANSACTION READ ONLY` and `SET LOCAL statement_timeout` (both last for this transaction only), then the SQL, and fetches the rows as dicts.
  - Logs either way. Errors are logged, then re-raised.
- **`_elapsed_ms(started)`**: milliseconds since `time.monotonic()` started.
- **`_log(sql, rows, ms, error)`**: appends one JSON line (time, source, SQL, rows, ms, error).

### The extracts
Files in `profiles/<company>/extracts/` whose names match `EXTRACT_COLUMNS` (`role_pipeline.sql`, `stage_events.sql`, `client_touches.sql`). The first line names the database: `-- source: platform` or `-- source: signals`.
- **`_source_name(sql)`**: reads that first line; raises if it is missing.
- **`_local(value, zone)`**: a timestamp with a timezone → the same moment as local wall-clock time, without a zone. The sheet's dates are local, so both sides compare the same way.
- **`_rows_in_order(table, rows, zone)`**: checks each result row has exactly the table's columns (none missing, none extra) and orders the values. A changed extract that drifts from the shape fails loudly instead of loading wrong data.
- **`load_extracts(engine, sources, extract_dir, timezone_name, report)`**
  - Runs every extract and loads its result as a table named after the file.
  - **One extract failing doesn't stop the others.** A database down, an unconfigured source or a wrong column becomes a `table_errors` entry, and that table keeps its previous contents.

**Tests:** `test_postgres.py` (read-only transaction, guard, logging, with a fake connection), `test_extracts.py` (shapes, failures, timezones), `test_postgres_live.py` (live, private).

---

## `engine/askdata/sources/snowflake.py` — the Snowflake engine and role search

**Why.** The public demo keeps its data in Snowflake. The same metric SQL runs there through the same `Engine` interface.

Snowflake stores unquoted names in upper case. The metric SQL uses lower-case unquoted names, which Snowflake resolves the same way, and result keys are lower-cased so the rest of the code sees the same rows as from DuckDB.

### Constants
`SEARCHED = "(role_title, description)"` (the columns role search looks in), `MAX_WORDS = 8`, `SNIPPET_CHARS = 300`, `LOAD_TIME_TTL_SECONDS = 600`.

### `class SnowflakeEngine`
`dialect = "snowflake"`, `source_label = "Snowflake tables"`.
- **`__init__(conn_params, timeout_seconds=15)`**
  - Connects with the `.env` parameters: a service user with key-pair sign-in and the read-only role.
  - `client_session_keep_alive=True` stops the session expiring while the bot runs; `STATEMENT_TIMEOUT_IN_SECONDS` stops runaway queries.
  - Runs `use secondary roles none`. New Snowflake users get every granted role as a secondary role, and secondary roles can authorise writes. Found in the final review: the agent's session also carried the loader role. The user's `DEFAULT_SECONDARY_ROLES` is now empty too, so this line is a second lock.
- **`query(sql, params=None)`**: runs SQL with a `DictCursor` and lower-cases the keys. `params` is used only by the role search: the connector quotes bound values, so a question can never become SQL text.
- **`loaded_at()`**: reads `max(loaded_at)` from `_load_log` (written by the loader) and caches it for 10 minutes. Without the cache, every tool call would cost an extra round trip. Raises a clear error if the demo was never loaded.

### `search_roles_tool(engine) -> ExtraTool`
The demo's extra tool. A keyword search with Snowflake's `SEARCH()` function, because trial accounts can't run Cortex Search. The code comment marks this as a shortcut to upgrade once Cortex is available.
- The tool spec tells the model it matches whole words only, so it should use the words a job description would contain ("data engineer pipelines", not "data engineering").
- `run(args)`:
  1. Lower-cases the question and splits it into words with `\w+`, so accented words like "análise" stay whole; duplicates go and at most 8 words are kept. No words → `ok=False` with an example.
  2. Clamps `limit` to 1–20 (default 5).
  3. Runs one query. `WHERE search(...)` keeps roles that match any of the words, and `matched_words` adds one per word found (`iff(search(...), 1, 0)` per word). Results are ordered by words matched, then newest request first. Every word is a bound value; the limit is an int it clamped itself.
  4. Returns `role_id`, `client`, `role_title`, a 300-character `snippet` (empty if the description is missing) and `matched_words`, with the source "Snowflake keyword search (synthetic data)" and the caveat that it matches keywords, not meaning.

**Tests:** `test_snowflake.py` (unit, with fakes: search shape, limits, accents, missing description, cached load time, secondary roles), `test_snowflake_demo.py` and `test_mcp_demo.py` (live, marked `snowflake`).
