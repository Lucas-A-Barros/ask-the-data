# Ask the Data: the complete code guide

Every file and every function in this repository, explained in plain words: what it does, why it is built that way, what calls it, and which tests pin it. Written 2026-11-29 and made publishable on 2026-11-30. When the code changes, the line numbers drift; the function names stay the place to search.

**If you are reading this in the public repository:** the project was built for a real firm, and this repository is its public twin on generated data. The guide also describes the parts that stay private: the firm's own profile (written here as `profiles/<company>/`), its live tests, and the scripts that export and scan this repository. They are named so the design reads complete, but they are not included here.

## How to read it

Read the parts in this order. Each one only uses ideas from the parts before it.

| Part | File | What it covers |
|---|---|---|
| 1 | [01-foundations.md](01-foundations.md) | Settings and profiles, table shapes, the load report, the access rule, the trust checks, the engines (DuckDB, the Engine protocol), the metric catalog and all 15 metrics |
| 2 | [02-data-sources.md](02-data-sources.md) | Getting data in: Google Sheets (auth, cell cleaning, tabs, the month tracker, reconciliation), Postgres (the read-only source and the extracts), Snowflake (engine and role search) |
| 3 | [03-tools-and-guard.md](03-tools-and-guard.md) | The SQL guard, and the Toolbox: the five tools the model can call, the Monday report, caveats |
| 4 | [04-agent-and-front-ends.md](04-agent-and-front-ends.md) | The agent loop, number grounding, the answer footer, the system prompt, start-up wiring (`app.py`), the Slack bot and the MCP server |
| 5 | [05-profiles-scripts-ops.md](05-profiles-scripts-ops.md) | The two profiles, the demo data generator, the Snowflake loader, the public export and leak scan, the Google login script, config files, CI |
| 6 | [06-tests.md](06-tests.md) | Every test file: what it pins, the fakes it uses, how to run each group |

`docs/walkthrough.md` follows one question end to end and is the best first read before Part 1. `docs/architecture.md` has the diagram.

## The repository at a glance

```
engine/askdata/          the engine (no company names allowed here: it is published)
  config.py              settings (.env) and profiles (profile.yaml)
  tables.py              the fixed shapes of the non-sheet tables
  load_report.py         what happened on the last data load
  access.py              who may see what (one function, today always yes)
  checks.py              freshness labels and the "too good to be true" flag
  store.py               the Engine protocol and the in-memory DuckDB engine
  semantic/catalog.py    the semantic layer: loads, validates and renders metrics
  semantic/metrics.yaml  the 15 metric definitions (SQL written once)
  sources/google_auth.py read-only Google Sheets login
  sources/cells.py       turns raw sheet cells into clean typed rows
  sources/sheet.py       loads every sheet tab and month tracker tab into DuckDB
  sources/reconcile.py   checks the revenue metric against the sheet's own grid
  sources/postgres.py    read-only Postgres access and the extract loader
  sources/snowflake.py   the Snowflake engine and the role search tool
  sql_guard.py           the gate every free SQL query passes
  tools.py               the Toolbox: the tools the model calls
  answer.py              answer checks (number grounding), footer, system prompt
  agent.py               the tool-calling loop with Claude
  app.py                 start-up wiring: settings in, Toolbox / Assistant out
  slack_app.py           the Slack bot
  mcp_server.py          the MCP server for Claude apps
profiles/<company>/      the private profile (not published: sheet ids, glossary, extracts, golden set)
profiles/demo/           the public profile (generator, Snowflake loader, golden set, README)
scripts/                 export_public.py (public twin + leak scan), google_login.py (not published)
tests/                   unit tests, live tests, evals
docs/                    walkthrough, architecture, this guide (the spec and plan are private)
```

## Five ideas that explain most of the code

1. **Semantic layer before free SQL.** A metric is SQL written once in `metrics.yaml`, with typed parameters. The model picks a metric by name, so "revenue" always means the same thing. Free SQL is the fallback.
2. **Two locks on every query.** The database users are read-only, and free SQL also passes `sql_guard.py`, which parses it and checks the tree (one SELECT, allowed tables and columns, no unknown functions, row limit).
3. **Numbers come only from tools.** `answer.py` checks every number in an answer against the tool results. The tools also do the arithmetic the model would otherwise do (percent of target, amount to go).
4. **Every figure carries its provenance.** A `ToolResult` has `source`, `how`, `as_of` and `caveats`; the footer prints them. Load problems, maturing rates and surprising spikes become caveats on exactly the answers they affect.
5. **One engine, two places for data.** The `Engine` protocol hides whether SQL runs in DuckDB (filled from the sheet) or Snowflake (the demo). sqlglot translates the metric SQL to each dialect.

## Words used in this guide

- **Profile**: a folder under `profiles/` with everything specific to one business: which sheet tabs to load, targets, glossary, which tables free SQL may read, golden cases.
- **Settings**: secrets and switches from `.env` (API keys, DSNs, Slack tokens).
- **Engine**: the object that runs SQL (`DuckDBEngine` or `SnowflakeEngine`).
- **Source**: an outside Postgres database (`platform`, `signals`) reached through `PostgresSource`.
- **Extract**: a saved SQL file in `profiles/<company>/extracts/` that pulls a flat table from a Postgres source into DuckDB at load time.
- **Metric**: one entry in `metrics.yaml`.
- **ToolResult**: what every tool returns: `ok`, `data`, `source`, `how`, `as_of`, `caveats`.
- **Golden case**: a number from a weekly report the agent must reproduce (`profiles/*/evals/golden.yaml`).
- **Caveat**: a sentence attached to a result that says why the number might be off.
