# Part 5: Profiles, scripts and operations

Everything outside the engine: the two profiles, the demo data generator, the Snowflake loader, the public export, the Google login script, the config files and CI.

---

## `profiles/<company>/` — the private profile (not published)

The real company's profile. It is never exported, and the folder and its test files carry the company's name, written here as `<company>`. Tests that read it carry the `private` marker and live in `*_<company>.py` / `*_live.py` files. It has the same shape as the demo profile below:

- **`profile.yaml`**
  - `sheet_id`: the company's master sheet, plus `refresh_minutes` and `timezone`.
  - `targets`: a quarterly revenue target and a monthly reactivations target.
  - `tabs`: the five raw-data tabs (roles, placements, staffing months, RPO months, clients), each with its header row and id column.
  - `revenue_tab`, the sheet's own revenue grid, used for reconciliation.
  - `internal_clients`: the company's own hiring, which the weekly report lists apart.
  - `monthly_tabs`: the month-by-month revenue tracker (one tab per month, the whole quarter) and its header mapping.
  - `sql_allowlist`: per Postgres database, the tables free SQL may read and which columns. Restricted tables like `persons` and `candidates` list only safe columns (no email, phone, résumé or notes).
  - `glossary`: the company's wording for its services and roles, and the weekly report's own rules:
    - projected closures are the author's own judgement, so the agent never estimates them;
    - new clients are counted on the date of their first call;
    - weekly revenue comes from the tracker (`report_revenue`), not the master sheet.
- **`extracts/*.sql`**: the three Postgres extracts (see Part 2). Each starts with `-- source: <database>` and returns exactly the `EXTRACT_COLUMNS` shape: `role_pipeline.sql`, `stage_events.sql` (no candidate names) and `client_touches.sql`.
- **`evals/golden.yaml`**: 33 cases taken from nine weekly reports. Each case has `id`, `question`, `metric`, `args`, `pick`, `expected`, `tolerance_pct` (counts 0, dollars 2) and `note` (where the number came from and what was checked), plus `xfail_reason` when it is a known miss. A known drift is written as a note, never by widening the tolerance. On the real data, 17 cases pass and 16 are known misses, each with its reason.
- **`slack-manifest.yaml`**: the manifest the Slack app was created from: bot scopes, Socket Mode, events.

---

## `profiles/demo/` — the public profile

- **`profile.yaml`**: no `sheet_id`, so `build_toolbox` picks Snowflake. `refresh_minutes: 10080` (a week), because the data is loaded by hand, so the age caveat only fires after two weeks. Its targets (400,000 a quarter, 20 reactivations a month), and the glossary without company names.
- **`README.md`**: becomes the public repo's front page. It covers what the project is, the five design ideas, results, how to run it, what is generated, and the known limits.
- **`evals/golden.yaml`**: generated, never edited by hand: four Fridays × five figures.

### `profiles/demo/generate.py` — synthetic data
Nothing is read from real data: names come from word lists, and every distribution is a round number chosen by hand. The tables have the columns the shared metrics use, so every metric runs on them unchanged. A fixed seed means the same data on every run.

**Constants:**
- `TODAY = 2026-11-29`; `LIFECYCLE_START` (touches start after the lifecycle system launched).
- `PREFIXES × SUFFIXES`: company names like "Coldspring Labs".
- `REGIONS` with weights, `CHANNELS`, `TALENT_PARTNERS` ("Talent Partner A".."D").
- `FIRST_YEAR_WEIGHTS`: the business grows every year.
- `ROLES_PER_CLIENT` with weights: most clients open 1–2 roles, a few open 20–30.
- `TITLES`: title → what the person will do, used to write role descriptions.
- `EXTRA_SENTENCES`.

**Functions:**
- **`_between(rng, start, end)`**: a random date in a range.
- **`_month_starts(first, last)`**: first days of every month from `first` to `last`.
- **`_clients(rng, today)`**: 120 clients, each with a region, channel and first-engagement date weighted by year.
- **`_roles(rng, clients, today)`**
  - Roles per client from the skewed weights; the first role on the client's first date.
  - About 7% of repeat roles are guarantees (≈5% of all roles), with payout 0 and "(replacement)" in the title.
  - Status by age: Open if ≤120 days, else Cancelled or On Hold.
  - A generated description per role; 10% staffing.
  - The `new_or_reactivated` flag: "Reactivated" for repeat roles, or for the 10% of clients that "worked with us before the records start".
- **`_placements(rng, roles, today)`**: for Direct Hire roles that aren't guarantees:
  - a 5% chance of a retainer (revenue, not a placement);
  - an 18% chance of a placement 20–90 days after the request, which marks the role Fulfilled.
- **`_staffing(rng, clients, today)`**: 15 contractors at 6 older clients, 4–24 months each, a fixed monthly profit, one row per contractor-month.
- **`_rpo(rng, clients, today)`**: 3 RPO clients with a monthly fee from a start month to today.
- **`_pipeline_and_events(rng, roles, placements)`**: `role_pipeline` rows (status group, recruiting status, finalists for open roles) and `stage_events` for placed roles (interview, offer sent, offer accepted).
- **`_touches(rng, clients, today)`**: 150 client touches after the lifecycle start; 30% got a response (replied / not hiring / opened a role).
- **`_month_tracker(rng, roles, placements, staffing, today)`**: three month tabs (this month and the two before), like the real tracker the report reads:
  - placements as Signed Contract or Already Started;
  - retainers as Retainer;
  - one Staffing - Current row per contractor-month;
  - plus Final Stages / Pending Offer / Dead rows for some recent open roles on this month's tab.
  - No RPO, like the real tracker.
- **`generate(seed=42, today=TODAY) -> dict`**: every table as `(columns, rows)`: roles, placements, staffing_months, rpo_months, clients, month_tracker, role_pipeline, stage_events, client_touches, and an empty internal_clients (the demo firm has no internal hiring).
- **`_rows(tables, name)`**: a table as a list of dicts.
- **`_monday_figures(tables, friday)`**: five Monday figures for one week, worked out **in plain Python, without the metric SQL**: revenue quarter to date (closes and retainers plus staffing months, no RPO), new clients, new roles, placements, reactivations month to date. The test then checks the SQL gets the same answers, which makes them an independent check.
- **`class _NoAliases(yaml.SafeDumper)`**: writes each date in full instead of `&id001` YAML references.
- **`write_golden(tables, path, today=TODAY)`**: cases for the last four Fridays into `evals/golden.yaml`.

**Run:** `python -m uv run python profiles/demo/generate.py` writes the golden file. **Tests:** `test_generate.py`:
- determinism;
- shapes equal the private tables;
- referential integrity;
- business-like distributions;
- every metric runs;
- the Python golden matches the SQL;
- no real client names (against a git-ignored list of real names).

### `profiles/demo/load_snowflake.py` — loading the demo into Snowflake
- `LOADER_ROLE = "ASKDATA_LOADER"`, `DEMO_DATABASE = "ASKDATA_DEMO"`.
- **`load(cur, tables)`**
  1. Builds every table as `<name>__new`: column types from `column_type`, then a bulk insert (skipped for empty tables).
  2. Only after **all** of them loaded, it swaps each one in (`alter table x swap with x__new`), creating the live table first on a first run, and drops the old copy.
  3. Appends the load time to `_load_log`.

  A failure while loading leaves the live tables and their load time as they were (found in the code review). The swaps themselves run one by one; the code comment marks that as a shortcut.
- **`main()`**: switches the `.env` connection to the loader role, refuses any database but `ASKDATA_DEMO` (the script replaces every table it loads), and runs `load` with the generated tables. The reader role gets SELECT on new tables through a future grant set up with the account.

**Run:** `python -m uv run python profiles/demo/load_snowflake.py`. **Tests:** `test_load_snowflake.py` (a failed load touches no live table; a good load swaps everything, then records the time).

**The Snowflake account** (a trial account on AWS):
- **Warehouse:** `ASKDATA_WH` (XSMALL, suspends after 60 s).
- **Database:** `ASKDATA_DEMO` (owned by `ASKDATA_LOADER`).
- **Roles:** `ASKDATA_READER` (SELECT only, with a future grant on new tables) and `ASKDATA_LOADER`.
- **Service user:** `ASKDATA_SVC`, key-pair sign-in, with `DEFAULT_SECONDARY_ROLES = ()`. The key is in `secrets/snowflake_askdata.p8`, git-ignored.
- **Cortex:** the trial blocks every AI function. Adding a payment method unlocks it.

---

## `scripts/export_public.py` — the public twin and the leak scan

**Why.** The public repo must contain no client names, people, sheet ids, database hosts, keys or the company name.

**How it stays safe:**
- Only files **git tracks** are copied, so git-ignored files (`.env`, keys, the private client list) can never leak.
- The script refuses to run while the copied files have uncommitted changes, so the export is what was committed and reviewed.
- On any scan hit, the export folder is deleted and the script exits non-zero.

**Constants:**
- `COPIED`: `engine`, `profiles/demo`, `tests`, `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, `.github`, `docs/architecture.md`, `docs/walkthrough.md`, `docs/guide`.
- `RENAMED`: the demo README becomes `README.md`.
- `PRIVATE_TEST`: test files left out: `*_<company>.py`, `*_live.py`, `evals/test_golden_metrics.py`, `test_export_public.py`.
- `ALWAYS_FLAGGED`: the company's name (any case) and the hosted-database domain.
- `PATTERNS`: real token and credential shapes:
  - Slack tokens (`xox?-<digit>`, `xapp-<digit>`);
  - Anthropic keys (`sk-ant-`);
  - Postgres connection strings that carry a user and password;
  - password assignments;
  - private key blocks.

  Matching shapes rather than bare prefixes means code like `startswith("xapp-")` isn't a hit.
- `NAME_COLUMNS`: columns that hold a client's or a person's name.

**Functions:**
- **`_tracked()`**: `git ls-files` for the copied paths, minus private tests.
- **`scan_file(path, denylist) -> list[str]`**: every hit in one file. Names match as whole words in any case, so "Acme" doesn't flag "Acmeville".
- **`export(dest, denylist) -> list[str]`**: copies each file (renaming the README) and scans it; returns all hits.
- **`private_terms() -> list[str]`**: everything private, read live:
  - loads the private sheet and tracker tabs into a DuckDB engine (and stops if any table fails, because the scan would be incomplete);
  - collects every value in every name column;
  - adds the platform's client and person names (trusted, uncapped queries), the sheet ids, the database hosts and project refs (parsed from the DSNs with `conninfo_to_dict`) and the Snowflake account parts;
  - drops terms under 3 characters.
- **`main()`**: `export_public.py <empty folder> [word ...]`.
  - Some private names are also ordinary English words. A person checks those hits by hand and passes the words as arguments, and they are left out of the scan.
  - It refuses a non-empty folder or a dirty tree, exports, deletes the folder on hits, and prints them.

**Publishing to the public repo:** export into an empty folder, replace the public repo's files with it, run the tests there, then commit and push.

**Tests:** `test_export_public.py` (what is copied, what stays behind, the scan's patterns and name matching).

---

## `scripts/google_login.py` — one-time Google login
**`main()`**
- Reads `GOOGLE_CREDENTIALS_FILE` (an OAuth desktop client file) and runs Google's local-server login flow with the read-only scope; a browser opens.
- Saves the token next to the client file (`...-token.json`, git-ignored). Delete that file to log out.

**Run:** `python -m uv run python scripts/google_login.py` (on each new computer).

---

## Config and project files

- **`pyproject.toml`**
  - Python ≥ 3.12. The dependencies:
    - `pyyaml`, `python-dotenv`;
    - `duckdb`, `sqlglot`, `psycopg[binary]`;
    - the Google API client and auth libraries;
    - `anthropic`, `slack-bolt`, `mcp`, `snowflake-connector-python`.
  - pytest: `pythonpath` adds `engine`, `tests`, `profiles/demo` and `scripts`, so tests import modules directly; `addopts` deselects `live` and `snowflake` tests by default; the markers `live`, `snowflake` and `private` are declared.
- **`uv.lock`**: exact versions, so every machine installs the same packages (`uv sync --frozen` in CI).
- **`.env.example`**: every setting with comments. Copy it to `.env` and fill it in. `.env` is git-ignored.
- **`.gitignore`**:
  - `.env`, `.venv`, caches, `logs/`, `.superpowers/` (the work ledger);
  - credential files (`*credentials*.json`, `*-token.json`, `client_secret*.json`, `*.pem`, `*.p8`), `secrets/`;
  - `tests/private_client_names.txt`.
- **`.github/workflows/tests.yml`**: on every push and pull request, sets up uv with Python 3.12, runs `uv sync --frozen`, then `uv run pytest -q` (unit tests only: no keys, no network).
- **`README.md`** (private repo): how to set up and run the private profile. The public README is `profiles/demo/README.md`.
- **`docs/`**:
  - `superpowers/`: the spec and the 15-task build plan (private, not published).
  - `walkthrough.md`: one question end to end.
  - `architecture.md`: a Mermaid diagram.
  - `guide/`: this guide. It is published with the public twin, so it names no company, client or person, and `export_public.py` scans it like every other file.
- **Not in git:** the build ledger, with every ruling and its cost if wrong.
