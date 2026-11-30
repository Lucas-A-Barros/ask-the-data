# Ask the Data

A read-only agent that answers plain-language questions about a recruiting firm's numbers, in Slack and through MCP, with the source, the method, the as-of date and the caveats on every figure.

It was built for a real firm's weekly report. This repository is its public twin: the same engine and the same metric definitions, running on Snowflake with generated data. No real company, client or person is in it.

```
You:    What are the Monday numbers?
Agent:  Quarter-to-date revenue is $299,200 against the $400,000 target (74.8%),
        which leaves $100,800 to go. Reactivations this month are 30 against
        the target of 20...

        Source: <the tables the figures came from>
        How:    <the metric's definition and its date window>
        As of:  2026-11-27 (data refreshed 2026-11-27 12:39)
        Caveats: <anything that could make a figure wrong>
```

## What it does

1. **Answers from reviewed metrics first.** 15 metrics (revenue, new clients, new roles, placements, reactivations, conversion rate, pipeline and more) live in one catalog, `engine/askdata/semantic/metrics.yaml`. Each one has its SQL, its parameters, a plain description and its caveats.
2. **Falls back to guarded free SQL.** When no metric fits, Claude can write a query. It runs only if the SQL guard accepts it.
3. **Searches roles by what the job is about.** On Snowflake, `search_roles` finds roles by keywords in their titles and descriptions, and the agent then asks a metric or a query for the numbers.
4. **Works in two places.** A Slack bot runs the agent loop itself. An MCP server gives the same tools to Claude Code or Claude Desktop.

See [docs/architecture.md](docs/architecture.md) for the diagram and how a question flows.

## Five design ideas

1. **Semantic layer before free SQL.** A metric is written once, reviewed, and translated to each engine's dialect with sqlglot. Every metric in this repo runs unchanged on DuckDB and on Snowflake.
2. **Guarded SQL.** Free SQL is parsed into a tree and checked as a tree: one SELECT, no writes, no file or network functions, only allowed tables and columns, and a row limit. The database role is read-only as well, so the guard is the second lock, not the only one.
3. **Number grounding.** Every number in an answer must appear in a tool result at the precision it is written. The model is told not to do arithmetic of its own, and the tools return the differences it would otherwise compute.
4. **Freshness and first-instinct checks.** Rates that are still maturing (a conversion rate on roles opened last month) are labelled directional or firming. A one-month figure far from the months before it gets a note to check it before acting.
5. **Evals from real reports.** The golden set is the figures people already reported, run through the metrics. Here those figures are computed in plain Python from the generated rows, independently of the metric SQL, and compared with what the SQL returns.

## Results on the generated data

1. 20 golden cases (five Monday figures for each of four Fridays) match on DuckDB and on Snowflake.
2. Every metric runs on both engines.
3. The unit tests need no account and no network.

## Run it

You need Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
uv sync
cp .env.example .env           # add ANTHROPIC_API_KEY; ASKDATA_PROFILE defaults to demo
uv run pytest                  # unit tests, no account needed
```

Load the demo into Snowflake. This needs a Snowflake user with a key pair, a loader role that owns the database, and a read-only role for the agent (see the comments in `.env.example`):

```
uv run python profiles/demo/load_snowflake.py
uv run pytest -m snowflake     # every metric and the golden set on Snowflake
```

Ask questions:

```
claude mcp add ask-the-data -- uv run python -m askdata.mcp_server     # Claude Code
uv run python -m askdata.slack_app                                      # Slack, with SLACK_ tokens in .env
```

## What is generated

`profiles/demo/generate.py` builds every table from a fixed random seed: 120 invented companies, about 520 roles with descriptions, placements, retainers, staffing months, RPO fees, pipeline stages and client touches. Company names combine two word lists, and people are named "Candidate 012" or "Talent Partner A". The shapes and the business patterns (a few large clients, most clients opening one or two roles, about one role in five filled) follow the real data. No value comes from it.

## Known limits

1. `search_roles` matches whole words, not meaning. Snowflake Cortex Search would be the upgrade, but trial accounts cannot run Cortex AI functions.
2. The demo data is loaded once by hand, so it does not change between questions.
