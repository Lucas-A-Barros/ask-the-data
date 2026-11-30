# Part 4: The agent, the answers and the front ends

How a question becomes an answer: the system prompt, the tool-calling loop with Claude, the number check, the footer, start-up wiring, and the two front ends (Slack and MCP).

---

## `engine/askdata/answer.py` — the answer checks, the footer and the system prompt

It has three jobs:
1. **`build_system_prompt`**: the model's standing instructions.
2. **`ungrounded_numbers`**: every number in an answer must come from a tool result. This finds the ones that don't: the model's own arithmetic, a misremembered figure, a hallucination.
3. **`format_answer`**: the answer plus a footer (source, how, as-of, caveats), built in code from the tool results, so it can't be invented.

### Regular expressions
- `_MONTH`: month names and abbreviations.
- `_NOT_QUANTITIES`: parts of a text that contain digits but aren't quantities: ISO dates (2026-11-20), written dates (Nov 20, 2026; 20 November) and week labels (week 47). They are blanked out before numbers are looked for, so a date doesn't count as an ungrounded number.
- `_NUMBER`: a number as people write it: `$1,250`, `31.8%`, `127K`, `1.2M`, `9`. Named groups capture the whole part, decimals, suffix (k/m/thousand/million) and a percent sign. The look-behind `(?<![\w.,])` stops it matching the middle of a word or number.
- `_MULTIPLIERS`: k/thousand = 1,000; m/million = 1,000,000.
- `YEARS = range(2020, 2031)`: a bare year ("in 2026") isn't a quantity.

### `class AgentAnswer`
`text`, `results` (every ToolResult in the conversation), `warning` (set when numbers stayed ungrounded), `tools_used` (tool names, for the log).

### `class _Quantity`
`value`, `step` (the precision shown: 1 for "1,250", 0.1 for "31.8", 1000 for "127K"), `shown` (as written), `is_percent`.

### Functions
- **`_quantities(text)`**: every quantity in a text, after blanking dates. Skips bare years. Works out `step` from the decimals and suffix, which is what makes rounding fair: "$127K" matches 127,350 because the precision shown is 1,000.
- **`numbers_in(text) -> list[float]`**: just the values. Used by the agent eval.
- **`_list_lengths(value)`**: walks a result's data and returns the length of every list in it. "3 new clients" is grounded when a result holds a list of 3 rows, even though the number 3 appears nowhere in the data.
- **`_allowed_numbers(results, targets)`**: every number a successful result contains, plus list lengths, plus the profile's targets. Two things are left out on purpose: failed results, and the `sql` echoed back by free SQL. Both only repeat what the model wrote, so a number the model typed into its own query can't ground itself (found in the code review).
- **`ungrounded_numbers(text, results, targets=()) -> list[str]`**
  - For each quantity in the answer, it looks for an allowed number within half the shown precision (`step / 2`).
  - For a percent it also tries the allowed number × 100, because a share stored as 0.318 can be shown as 31.8%.
  - Returns the ungrounded numbers as written.
- **`format_answer(answer) -> str`**
  - The answer text, then a footer from the successful results that carry a `how`. A schema lookup alone gives no footer.
  - `Source:` lists every source once; `How:` shows the free SQL if one was used, else the last result's `how`; `As of:` is the last result's.
  - `Caveats:` starts with the warning, if any, then every caveat once, as bullets.
- **`build_system_prompt(profile, catalog_text, today) -> str`**
  - The model's instructions: today's date and timezone, how weeks and quarters work, the targets, then six rules:
    1. Numbers only from tools, no own arithmetic, digits not words, whole dollars.
    2. Metrics before free SQL.
    3. Say what you can't answer; never guess.
    4. Don't claim the client lifecycle system caused a result.
    5. Don't celebrate a "check the data first" number.
    6. The profile's glossary (wording and Monday-report rules).
  - Then the metric catalog text, and the answer style: two to four sentences, without repeating the footer.

**Tests:** `test_answer.py` (17 tests: formats, rounding, percentages, list lengths, dates, years, echoes, the footer, the prompt).

---

## `engine/askdata/agent.py` — the tool-calling loop

The plain Messages API with tool use, no agent framework, so the whole loop is readable in one screen:
1. Send the question, the conversation so far and the tool definitions.
2. If the model asks for tools, run each through `Toolbox.call` and send the results back. A failed tool goes back as an error the model can explain.
3. When the model answers in text, check every number against the tool results. If some aren't there, ask once more, then add a warning.
4. Stop after `max_turns` model calls, whatever happens.

The model's whole reply goes back into the conversation unchanged: it can hold thinking blocks between tool calls, and the API expects them back.

### Constants
`MAX_TOKENS = 16000`, `EFFORT = "medium"`, `FALLBACK_BETA` (if a safety check declines a question, the API retries it on a fallback model in the same call), `STEP_LIMIT_TEXT`, `REFUSAL_TEXT`.

### Functions
- **`_ask_model(client, model, system, tools, messages)`**: one call to `client.beta.messages.create` with the system prompt, tools, messages, effort and `cache_control` (the system prompt and tools repeat on every call, so caching them saves cost), plus the fallback beta.
- **`_text_of(response)`**: joins the text blocks of a reply.
- **`answer_question(question, history, toolbox, client, model, user, system, max_turns=8) -> AgentAnswer`**
  - The messages start as `history` plus the new question.
  - Each turn:
    - **A refusal** → a fixed refusal answer.
    - **Tool calls** → run each one, collect the results (all results go back in one user message, as the API requires), record the tool names, continue.
    - **`pause_turn`** → send the conversation back to resume.
    - **Text** → check the numbers. Grounded → return. Not grounded the first time → send one correction message ("use a tool to get them or remove them ... do not mention this check") and continue. Still not grounded → return the text with a warning naming the numbers.
  - After 8 model calls → the step-limit text.

**Tests:** `test_agent.py` (11 tests with a `FakeClient` that replays scripted replies: tool round trips, the retry, the warning, refusals, the step limit, errors going back to the model). The live agent eval is `tests/evals/test_golden_agent_<company>.py` (private).

---

## `engine/askdata/app.py` — start-up wiring

The front ends call `build_toolbox` once at start-up. It loads the profile and catalog and starts a background thread that fills the engine (sheet tabs, then the database extracts) and reloads everything every `refresh_minutes`.

The first load takes about a minute, and an MCP client gives up on a server that is slow to start. So `build_toolbox` returns before the load finishes, and until then the data tools answer that the data is still loading. A failed reload keeps the previous data; the problem shows up as a caveat.

### Constants
`CATALOG_PATH` (the `metrics.yaml` next to the code), `QUERY_LOG = logs/queries.jsonl`.

### `class DataLoader`
- **`__init__(engine, profile, settings, catalog, sources)`**: the first report says `loading=True`.
- **`load() -> LoadReport`**: runs `refresh` (the sheet), then `load_extracts` if the profile has an `extracts/` folder. After a failed sheet refresh, the load time is left as it was, so the main tables don't look fresher than they are (found in the second audit). Any unexpected exception becomes a report with `error` set, and the previous data keeps serving.
- **`current()`**: the latest report. The Toolbox gets this method as its `load_report`.
- **`keep_fresh()`**: load now, then sleep `refresh_minutes` and load again, forever. It runs in a daemon thread, so it dies with the process.

### Functions
- **`_sources(settings, profile)`**: a `PostgresSource` for each database that has a DSN in `.env` (`platform`, `signals`), with its allowlist from the profile.
- **`build_toolbox(settings, start_refresh_thread=True) -> Toolbox`**
  - Loads the profile and catalog. A profile with no `sheet_id` goes to `_snowflake_toolbox`.
  - Otherwise it builds the DuckDB engine, sources and loader, and starts the refresh thread. Tests and evals pass `False` to load synchronously instead.
  - `today` is a function in the profile's timezone.
- **`_snowflake_toolbox(settings, profile, catalog, zone)`**: requires the `SNOWFLAKE_` settings, connects the engine, and adds the `search_roles` extra tool. Nothing refreshes: the loader script filled Snowflake beforehand.
- **`class Assistant`**: the toolbox plus the model client.
  - **`ask(question, history=None, user="")`**: rebuilds the system prompt per question, so "today" is always right. It only changes once a day, so the prompt cache still holds within a day. Then it runs `answer_question`.
- **`build_assistant(settings, start_refresh_thread=True) -> Assistant`**: the toolbox plus an `anthropic.Anthropic` client with the API key from settings.

**Tests:** `test_app.py` (load order, sources only when configured, the failed-refresh load time, background loading, today's date in the prompt, the Snowflake branch).

---

## `engine/askdata/slack_app.py` — the Slack bot

**Socket Mode**: the bot opens a connection to Slack from this machine, so no public URL or server is needed. For each question it:
1. adds an 👀 reaction so people know it is working;
2. reads the thread so far, so follow-ups ("and September?") make sense;
3. asks the agent and replies in the thread, footer included;
4. logs one JSON line.

It never crashes on a question: any failure becomes a short reply saying something went wrong and that nothing was changed.

### Constants
- `MENTION` (`<@U123>` tags), `BOLD` (`**x**`), `FOOTER_START` (where the bot's footer begins in its own earlier replies).
- `MAX_TURNS_OF_HISTORY = 10`, `QUESTION_LOG = logs/questions.jsonl`.
- `HINT`: the reply to an empty mention.

### `class Deps`
What `handle_question` needs: `assistant` (anything with `ask`), `bot_user_id`, `log_path`, `channels`, `users`. Tests pass stand-ins.

### Functions
- **`strip_mention(text)`**: removes the `@bot` tag and extra spaces.
- **`thread_history(messages, bot_user_id)`**
  - Turns earlier thread messages into model turns: the bot's own replies become `assistant` turns **without their footer** (the model wrote only the answer part); everyone else's become `user` turns.
  - Keeps the last 10 question-and-answer pairs, and drops leading assistant turns, because the conversation sent to the model must start with a question.
- **`to_slack_markdown(text)`**: `**bold**` → `*bold*` (Slack's style).
- **`_log_question(deps, user, question, tools, started, error)`**: appends `{time, user, question, tools, ms, error}` to the question log.
- **`handle_question(text, thread_messages, user, deps) -> str`**: the reply to post; never raises. An empty question gets the hint. Otherwise it builds the history and asks the assistant. Any exception is logged and becomes "Something went wrong on my side: ... Nothing was changed anywhere." Then the question is logged and the answer formatted.
- **`is_allowed(event, channels, users)`**: a DM is allowed only from a listed user; a channel message only in a listed channel. The bot user can be in many channels for other jobs; everywhere else it stays silent.
- **`_reply_if_allowed(event, client, deps)`**: replies, or logs that it ignored the message.
- **`_earlier_messages(client, channel, thread_ts, current_ts)`**: the thread's earlier messages, reading **every page** of `conversations_replies` (Slack pages oldest first, so stopping at one page lost the recent turns of long threads; found in the second audit). Excludes the current message.
- **`_reply(event, client, deps)`**: adds the 👀 reaction, reads the thread (answering without it if that fails), gets the reply, posts it in the thread, removes the reaction. Reaction failures are only logged.
- **`main()`**
  - Checks the Slack tokens. The app token must be an `xapp-` app-level token, which Socket Mode needs.
  - Refuses to start with no allowed channel or user.
  - Builds the assistant and finds the bot's own user ID.
  - Registers handlers: `app_mention` for channels, and `message` for DMs from people (not bots, not edits), then starts Socket Mode.

**Run:** `python -m uv run python -m askdata.slack_app`. **Only one copy may run at a time**: two Socket Mode connections split the events between them.
**Tests:** `test_slack_app.py` (19 tests: mentions, history, footers, the allowlist, paging, errors, logging).

---

## `engine/askdata/mcp_server.py` — the MCP server

The same tools, for Claude apps (Claude Code, Claude Desktop). Here **the Claude app is the agent**: it decides which tool to call and writes the answer. This server only exposes the toolbox. So the number check and the footer formatting don't run over MCP, but every tool result still carries its source, how, as-of and caveats. Every tool is marked read-only, which MCP clients can show and rely on. It runs over stdio (the Claude app starts it as a subprocess), so logs go to stderr: stdout carries the protocol.

### Constants
`SERVER_NAME = "ask-the-data"`, `MCP_USER = "mcp"` (the access rule sees MCP calls as this user), `READ_ONLY` (tool annotations: read-only, not destructive, idempotent).

### `build_server(box) -> MCPServer`
- Creates the server with short instructions: prefer metrics, pass caveats on, do no arithmetic. The descriptions come from `box.specs()`, so MCP and Slack describe tools identically.
- Defines one Python function per tool, with typed parameters. The MCP library builds each tool's input schema from the signature. Each function calls `box.call(...)` and returns the `ToolResult` JSON:
  - `get_metric(name, start, end, months)`
  - `monday_report(as_of)`
  - `describe_schema(source)`
  - `run_readonly_sql(source, sql)`
  - `search_roles(query, limit)`
- Registers the four core tools, plus a wrapper for each extra tool the profile has (`extra_wrappers` map). An extra tool with no wrapper raises `KeyError` at start-up instead of silently missing.
- A contract test keeps each function's parameters equal to the toolbox's input schema.

### `main()`
Logging to stderr, then `build_server(build_toolbox(load_settings())).run("stdio")`. Thanks to the background load, the server answers Claude Code's handshake at once.

**Add to Claude Code:** `claude mcp add ask-the-data -- python -m uv run --directory <repo path> python -m askdata.mcp_server`.
**Tests:** `test_mcp_server.py` (tools match the toolbox, descriptions, read-only marks, calls, extra tools, the loud failure), `test_mcp_demo.py` (a real stdio round trip on Snowflake).
