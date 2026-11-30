import json
from types import SimpleNamespace

from askdata.answer import AgentAnswer
from askdata.slack_app import Deps, handle_question, strip_mention, thread_history, to_slack_markdown
from askdata.tools import ToolResult

RESULT = ToolResult(True, {"value": 1250}, "Master Dash", "Revenue by closed date.", "2026-10-31", [])


class FakeAssistant:
    def __init__(self, answer=None, error=None):
        self.answer = answer or AgentAnswer("It was $1,250.", [RESULT], None, ["get_metric"])
        self.error = error
        self.asked = []

    def ask(self, question, history=None, user=""):
        self.asked.append((question, history, user))
        if self.error:
            raise self.error
        return self.answer


def make_deps(tmp_path, assistant=None):
    return Deps(assistant=assistant or FakeAssistant(), bot_user_id="U0BOT", log_path=tmp_path / "questions.jsonl")


# --- reading Slack messages ---------------------------------------------------------

def test_strip_mention():
    assert strip_mention("<@U0BOT> what was October revenue?") == "what was October revenue?"
    assert strip_mention("  hey <@U0BOT>   revenue?  ") == "hey revenue?"


def test_thread_history_alternates_and_drops_footer():
    msgs = [{"user": "U1", "text": "<@U0BOT> Oct revenue?"},
            {"user": "U0BOT", "text": "It was $1,250.\n\n_Source:_ Master Dash\n_As of:_ ..."},
            {"user": "U1", "text": "and September?"}]
    assert thread_history(msgs[:-1], "U0BOT") == [
        {"role": "user", "content": "Oct revenue?"}, {"role": "assistant", "content": "It was $1,250."}]


def test_thread_history_keeps_the_last_ten_turns():
    msgs = []
    for i in range(15):
        msgs.append({"user": "U1", "text": f"question {i}"})
        msgs.append({"user": "U0BOT", "text": f"answer {i}"})
    history = thread_history(msgs, "U0BOT")
    assert len(history) == 20 and history[0] == {"role": "user", "content": "question 5"}


def test_thread_history_starts_with_a_question():
    # the API needs the first message to be the user's
    msgs = [{"user": "U0BOT", "text": "Hello"}, {"user": "U1", "text": "Revenue?"}]
    assert thread_history(msgs, "U0BOT")[0]["role"] == "user"


def test_thread_history_skips_empty_messages():
    assert thread_history([{"user": "U1", "text": "<@U0BOT>"}], "U0BOT") == []


def test_bold_becomes_slack_bold():
    assert to_slack_markdown("Revenue was **$1,250**.") == "Revenue was *$1,250*."


# --- answering ------------------------------------------------------------------------

def test_handle_question_returns_the_answer_with_its_footer(tmp_path):
    out = handle_question("<@U0BOT> October revenue?", [], "U1", make_deps(tmp_path))
    assert out.startswith("It was $1,250.") and "_Source:_ Master Dash" in out


def test_the_question_reaches_the_agent_without_the_mention(tmp_path):
    assistant = FakeAssistant()
    msgs = [{"user": "U1", "text": "<@U0BOT> Oct revenue?"}, {"user": "U0BOT", "text": "It was $1,250."}]
    handle_question("<@U0BOT> and September?", msgs, "U1", make_deps(tmp_path, assistant))
    question, history, user = assistant.asked[0]
    assert question == "and September?" and len(history) == 2 and user == "U1"


def test_handle_question_survives_an_exception(tmp_path):
    out = handle_question("x", [], "U1", make_deps(tmp_path, FakeAssistant(error=TimeoutError("anthropic timeout"))))
    assert "went wrong" in out and "timeout" in out and "Nothing was changed" in out


def test_an_error_ending_in_a_period_does_not_get_two(tmp_path):
    # Live: "Connection error.. Nothing was changed anywhere."
    out = handle_question("x", [], "U1", make_deps(tmp_path, FakeAssistant(error=ConnectionError("Connection error."))))
    assert ".." not in out


def test_empty_question_gets_a_hint(tmp_path):
    assistant = FakeAssistant()
    assert "Ask me" in handle_question("<@U0BOT>", [], "U1", make_deps(tmp_path, assistant))
    assert assistant.asked == []


def test_each_question_is_logged_as_one_json_line(tmp_path):
    deps = make_deps(tmp_path)
    handle_question("October revenue?", [], "U1", deps)
    entry = json.loads(deps.log_path.read_text(encoding="utf-8").splitlines()[0])
    assert entry["user"] == "U1" and entry["question"] == "October revenue?"
    assert entry["tools"] == ["get_metric"] and entry["error"] is None and entry["ms"] >= 0


def test_a_failure_is_logged_too(tmp_path):
    deps = make_deps(tmp_path, FakeAssistant(error=RuntimeError("boom")))
    handle_question("x", [], "U1", deps)
    entry = json.loads(deps.log_path.read_text(encoding="utf-8").splitlines()[0])
    assert "boom" in entry["error"]


# --- the Slack glue ---------------------------------------------------------------------

class FakeSlack:
    def __init__(self, thread=None):
        self.thread = thread or []
        self.calls = []

    def reactions_add(self, **kwargs):
        self.calls.append(("reactions_add", kwargs))

    def reactions_remove(self, **kwargs):
        self.calls.append(("reactions_remove", kwargs))

    def conversations_replies(self, **kwargs):
        self.calls.append(("conversations_replies", kwargs))
        return {"messages": self.thread}

    def chat_postMessage(self, **kwargs):
        self.calls.append(("chat_postMessage", kwargs))


def test_a_new_question_is_answered_in_a_thread_under_it(tmp_path):
    from askdata.slack_app import _reply
    slack = FakeSlack()
    _reply({"channel": "C1", "ts": "100.1", "user": "U1", "text": "<@U0BOT> revenue?"}, slack, make_deps(tmp_path))
    names = [name for name, _ in slack.calls]
    assert names == ["reactions_add", "chat_postMessage", "reactions_remove"]  # no thread to read yet
    post = dict(slack.calls)["chat_postMessage"]
    assert post["thread_ts"] == "100.1" and post["text"].startswith("It was $1,250.")


def test_a_follow_up_reads_the_thread_without_the_current_message(tmp_path):
    from askdata.slack_app import _reply
    thread = [{"ts": "100.1", "user": "U1", "text": "<@U0BOT> Oct revenue?"},
              {"ts": "100.2", "user": "U0BOT", "text": "It was $1,250."},
              {"ts": "100.3", "user": "U1", "text": "<@U0BOT> and September?"}]
    assistant = FakeAssistant()
    _reply({"channel": "C1", "ts": "100.3", "thread_ts": "100.1", "user": "U1", "text": "<@U0BOT> and September?"},
           FakeSlack(thread), make_deps(tmp_path, assistant))
    question, history, _ = assistant.asked[0]
    assert question == "and September?" and [m["content"] for m in history] == ["Oct revenue?", "It was $1,250."]


def test_a_long_thread_is_read_to_the_end(tmp_path):
    # Slack returns a thread oldest first, one page at a time.
    from askdata.slack_app import _earlier_messages

    class PagedSlack:
        def conversations_replies(self, cursor=None, **kwargs):
            if cursor is None:
                return {"messages": [{"ts": "1"}], "response_metadata": {"next_cursor": "page2"}}
            return {"messages": [{"ts": "2"}, {"ts": "3"}], "response_metadata": {"next_cursor": ""}}

    assert [m["ts"] for m in _earlier_messages(PagedSlack(), "C1", "1", "3")] == ["1", "2"]


# --- where the bot may answer -------------------------------------------------------------

def test_the_bot_answers_only_in_listed_channels():
    from askdata.slack_app import is_allowed
    assert is_allowed({"channel": "C1", "channel_type": "channel", "user": "U9"}, ("C1",), ())
    assert not is_allowed({"channel": "C7", "channel_type": "channel", "user": "U9"}, ("C1",), ())


def test_direct_messages_only_from_listed_people():
    from askdata.slack_app import is_allowed
    assert is_allowed({"channel": "D5", "channel_type": "im", "user": "U1"}, ("C1",), ("U1",))
    assert not is_allowed({"channel": "D6", "channel_type": "im", "user": "U2"}, ("C1",), ("U1",))


def test_a_mention_outside_the_list_gets_no_reply_at_all(tmp_path):
    from askdata.slack_app import _reply_if_allowed
    slack = FakeSlack()
    deps = make_deps(tmp_path)
    deps.channels, deps.users = ("C1",), ()
    _reply_if_allowed({"channel": "C7", "ts": "1.1", "user": "U9", "text": "<@U0BOT> hi"}, slack, deps)
    assert slack.calls == []
