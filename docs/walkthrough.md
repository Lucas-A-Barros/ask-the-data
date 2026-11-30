# One question, end to end

This traces one question from the Slack message to the footer on the reply, naming the function that does each step. Use it to read the code in order.

The question: **"@Ask the Data what was Q4 revenue as of last Friday?"**, sent in an allowed channel on Monday 2026-11-23.

## 1. Start-up, before any question (`app.py`)

1. `slack_app.main()` calls `build_assistant()`, which calls `build_toolbox()`.
2. `build_toolbox()` reads the profile folder (`config.load_profile`) and the metric catalog (`semantic/catalog.load_catalog`).
3. A profile with a spreadsheet gets a `DuckDBEngine` (`store.py`), an in-memory database. `DataLoader.load()` fills it:
   1. `sources/sheet.refresh()` reads each tab, drops blank-id rows, turns unreadable money cells into NULL and counts them.
   2. `sources/postgres.load_extracts()` runs each `.sql` file in `profiles/<name>/extracts/` against its database and loads the rows.
   3. The result is a `LoadReport`: rows per table, bad cells, reconciliation differences, errors.
4. A background thread (`DataLoader.keep_fresh`) reloads everything every `refresh_minutes`. A failed reload keeps the old data and records why.
5. A profile without a spreadsheet (the public demo) gets a `SnowflakeEngine` instead, plus the `search_roles` tool. Nothing reloads; a loader script filled Snowflake beforehand.

## 2. The message arrives (`slack_app.py`)

1. Slack sends an `app_mention` event over Socket Mode. `on_mention` calls `_reply_if_allowed`.
2. `is_allowed` checks the channel (or, for a DM, the person) against `ASKDATA_SLACK_CHANNELS` / `ASKDATA_SLACK_USERS`. Anywhere else the bot stays silent.
3. `_reply` adds the 👀 reaction, reads the earlier messages of the thread (`_earlier_messages`, every page), and calls `handle_question`.
4. `handle_question` strips the mention, turns the thread into model turns (`thread_history`), and calls `Assistant.ask`. It never raises: any error becomes a short "Something went wrong on my side" reply that says nothing was changed.

## 3. The model picks a tool (`app.py`, `agent.py`)

1. `Assistant.ask` builds the system prompt fresh (`answer.build_system_prompt`): today's date, the profile's glossary and targets, the rules (no arithmetic of its own, pass caveats on), and the metric catalog in plain words.
2. `agent.answer_question` sends the question with the tool definitions from `Toolbox.specs()`: `get_metric`, `monday_report`, `describe_schema`, `run_readonly_sql` (and `search_roles` on Snowflake).
3. The model answers with a tool call, here something like `get_metric(name="revenue", start="2026-10-01", end="2026-11-20")`. It worked out "Q4" and "last Friday" from today's date in the prompt.

## 4. The tool runs (`tools.py`, `semantic/catalog.py`, `store.py`)

1. `Toolbox.call` checks the tool exists and the required arguments are there. It never raises: problems come back as `ok=False` with a reason the model can act on.
2. `Toolbox.get_metric` finds the metric (or suggests close names), checks access (`access.can_see`), and types the arguments (`metric_args`): dates must be dates, the start must not be after the end.
3. `render_sql` fills the metric's SQL with the values and translates it to the engine's dialect with sqlglot. The SQL is written once in `metrics.yaml`.
4. The engine runs it. DuckDB has no file or network access and stops a query after 15 seconds; Snowflake runs it under a read-only role.
5. The rows come back with a headline value (`headline`). Then `_metric_caveats` adds:
   1. **Freshness label:** whether a maturing rate is still directional or firming (`checks.freshness_label`).
   2. **First instinct:** whether a one-month figure is far from the months before it (`_first_instinct`).
   3. **Load problems:** a failed refresh, a table that did not load, bad cells in columns this metric uses, reconciliation differences.
   4. **Age:** the data is older than twice the refresh interval.
   5. **The metric's own caveat** from the catalog.
6. The result is a `ToolResult`: `data`, `source`, `how`, `as_of`, `caveats`. It goes back to the model as JSON.

If the model writes its own SQL instead, `run_readonly_sql` sends it through `sql_guard.guard_sql` first: one SELECT, no writes, no file or network functions, only allowed tables and columns, one alias per table, and a row limit.

## 5. The answer is checked (`agent.py`, `answer.py`)

1. The model writes the answer in words.
2. `ungrounded_numbers` takes every number in the text, at the precision it is written (so "$127K" is checked as roughly 127,000), and looks for it in the tool results, the list lengths and the profile targets.
3. If a number has no source, the model is asked once to fix it with a tool or remove it. If it still has one, the answer keeps a visible warning naming those numbers.
4. A loop guard stops after 8 steps with "I couldn't finish this within my step limit."

## 6. The reply (`answer.py`, `slack_app.py`)

1. `format_answer` adds the footer under the text:
   1. `Source:` where every figure came from.
   2. `How:` the metric's definition and the date window.
   3. `As of:` the date the figure is for, and when the data was last refreshed.
   4. `Caveats:` every caveat, each once.
2. `to_slack_markdown` turns `**bold**` into Slack's `*bold*`.
3. `_reply` posts it in the thread and removes the 👀 reaction. Before that, `handle_question` already wrote one line to `logs/questions.jsonl` through `_log_question`: who, the question, which tools, how long, any error.

## The same question over MCP

In Claude Code, the Claude app is the agent. `mcp_server.build_server` exposes the same toolbox tools, all marked read-only, and returns each `ToolResult` as JSON. Steps 1 and 4 are the same. Steps 2, 3, 5 and 6 belong to the Claude app, so the number check and the footer formatting do not run there; the tool results still carry their source, how, as-of and caveats.
