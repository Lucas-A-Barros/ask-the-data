"""The Slack front end: mention the bot in a channel, or DM it.

Socket Mode: the bot opens a connection to Slack from this machine, so no
public URL or server is needed. For each question it:
  1. adds an "eyes" reaction so people know it is working
  2. reads the thread so far, so follow-ups ("and September?") make sense
  3. asks the agent and replies in the thread, footer included
  4. logs one JSON line (who, what, which tools, how long, any error)

It never crashes on a question: any failure becomes a short reply saying
something went wrong, and that nothing was changed.

Run:  python -m uv run python -m askdata.slack_app
"""

import json
import logging
import re
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from askdata.answer import format_answer

MENTION = re.compile(r"<@[A-Z0-9]+>")
BOLD = re.compile(r"\*\*(.+?)\*\*")
FOOTER_START = re.compile(r"\n\n_(Source|Caveats):_")
MAX_TURNS_OF_HISTORY = 10
QUESTION_LOG = Path("logs") / "questions.jsonl"
HINT = ("Ask me about revenue, placements, new clients, reactivations or roles. For example: "
        "\"What was Q4 revenue as of last Friday?\" or \"Give me this week's Monday numbers.\"")

log = logging.getLogger("askdata.slack")


@dataclass
class Deps:
    """What handle_question needs; tests pass stand-ins."""
    assistant: object  # anything with ask(question, history, user) -> AgentAnswer
    bot_user_id: str
    log_path: Path
    channels: tuple[str, ...] = ()  # where the bot may answer (empty: no channel)
    users: tuple[str, ...] = ()  # whose direct messages it answers (empty: nobody's)


# --- reading Slack messages ------------------------------------------------------------

def strip_mention(text: str) -> str:
    """The question without the @bot mention and extra spaces."""
    return " ".join(MENTION.sub(" ", text or "").split())


def thread_history(messages: list[dict], bot_user_id: str) -> list[dict]:
    """Earlier messages in the thread as the conversation the model expects.

    The bot's own replies lose their footer (the model wrote only the answer
    part); only the last 10 question-and-answer turns are kept.
    """
    history = []
    for message in messages:
        if message.get("user") == bot_user_id:
            text = FOOTER_START.split(message.get("text", ""))[0].strip()
            role = "assistant"
        else:
            text = strip_mention(message.get("text", ""))
            role = "user"
        if text:
            history.append({"role": role, "content": text})

    history = history[-2 * MAX_TURNS_OF_HISTORY:]
    while history and history[0]["role"] != "user":
        history.pop(0)  # the conversation sent to the model must start with a question
    return history


def to_slack_markdown(text: str) -> str:
    """Slack writes bold as *x*, not **x**."""
    return BOLD.sub(r"*\1*", text)


# --- answering ---------------------------------------------------------------------------

def _log_question(deps: Deps, user: str, question: str, tools: list[str], started: float,
                  error: str | None) -> None:
    entry = {
        "time": datetime.now(timezone.utc).isoformat(),
        "user": user,
        "question": question,
        "tools": tools,
        "ms": int((time.monotonic() - started) * 1000),
        "error": error,
    }
    deps.log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(deps.log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def handle_question(text: str, thread_messages: list[dict], user: str, deps: Deps) -> str:
    """The reply to post. Never raises."""
    question = strip_mention(text)
    if not question:
        return HINT
    started = time.monotonic()
    try:
        history = thread_history(thread_messages, deps.bot_user_id)
        answer = deps.assistant.ask(question, history, user=user)
    except Exception as error:
        log.error("Question failed: %s", traceback.format_exc())
        reason = f"{type(error).__name__}: {error}"
        _log_question(deps, user, question, [], started, reason)
        return f"Something went wrong on my side: {reason[:200].rstrip('.')}. Nothing was changed anywhere."
    _log_question(deps, user, question, answer.tools_used, started, None)
    return to_slack_markdown(format_answer(answer))


# --- the Slack app -----------------------------------------------------------------------

def is_allowed(event: dict, channels: tuple[str, ...], users: tuple[str, ...]) -> bool:
    """Answer only in listed channels, and only listed people's direct messages.

    The bot user can be in many channels for other jobs; everywhere else it stays silent.
    """
    if event.get("channel_type") == "im":
        return event.get("user") in users
    return event.get("channel") in channels


def _reply_if_allowed(event: dict, client, deps: Deps) -> None:
    if is_allowed(event, deps.channels, deps.users):
        _reply(event, client, deps)
    else:
        log.info("Ignored a message in %s (not on the allowlist).", event.get("channel"))


def _earlier_messages(client, channel: str, thread_ts: str, current_ts: str) -> list[dict]:
    """The thread's messages before the current one (none if this starts the thread)."""
    if thread_ts == current_ts:
        return []
    messages, cursor = [], None
    while True:  # Slack pages a thread oldest first, so read to the end to get the recent turns
        page = client.conversations_replies(channel=channel, ts=thread_ts, limit=200, cursor=cursor)
        messages += page.get("messages", [])
        cursor = (page.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return [m for m in messages if m.get("ts") != current_ts]


def _reply(event: dict, client, deps: Deps) -> None:
    channel = event["channel"]
    thread_ts = event.get("thread_ts") or event["ts"]
    try:
        client.reactions_add(channel=channel, timestamp=event["ts"], name="eyes")
    except Exception:
        log.warning("Could not add the eyes reaction", exc_info=True)

    try:
        earlier = _earlier_messages(client, channel, thread_ts, event["ts"])
    except Exception:
        log.warning("Could not read the thread; answering without it", exc_info=True)
        earlier = []
    reply = handle_question(event.get("text", ""), earlier, event.get("user", ""), deps)
    client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=reply)

    try:
        client.reactions_remove(channel=channel, timestamp=event["ts"], name="eyes")
    except Exception:
        log.warning("Could not remove the eyes reaction", exc_info=True)


def main() -> None:
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    from askdata.app import build_assistant
    from askdata.config import load_settings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_settings()
    if not settings.slack_bot_token or not settings.slack_app_token:
        raise SystemExit("SLACK_BOT_TOKEN and SLACK_APP_TOKEN must be set in .env.")
    if not settings.slack_app_token.startswith("xapp-"):
        raise SystemExit("SLACK_APP_TOKEN must be an app-level token (it starts with xapp-).")

    app = App(token=settings.slack_bot_token)
    if not settings.slack_channels and not settings.slack_users:
        raise SystemExit("Set ASKDATA_SLACK_CHANNELS (channel IDs) and/or ASKDATA_SLACK_USERS (user IDs "
                         "for direct messages) in .env: the bot answers nowhere else.")
    deps = Deps(assistant=build_assistant(settings), bot_user_id=app.client.auth_test()["user_id"],
                log_path=QUESTION_LOG, channels=settings.slack_channels, users=settings.slack_users)

    @app.event("app_mention")
    def on_mention(event, client):
        _reply_if_allowed(event, client, deps)

    @app.event("message")
    def on_direct_message(event, client):
        # only direct messages from people; channel messages arrive as mentions above
        if event.get("channel_type") == "im" and not event.get("bot_id") and not event.get("subtype"):
            _reply_if_allowed(event, client, deps)

    log.info("Ask the Data is listening in Slack (Socket Mode).")
    SocketModeHandler(app, settings.slack_app_token).start()


if __name__ == "__main__":
    main()
