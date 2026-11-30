from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from askdata.agent import answer_question
from askdata.answer import ungrounded_numbers
from askdata.config import Profile
from askdata.semantic.catalog import load_catalog
from askdata.load_report import LoadReport
from askdata.tools import Toolbox
from fixtures import tiny_engine

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
PROFILE = Profile(name="t", sheet_id=None, tabs={}, targets={"quarter_revenue_usd": 400000,
                  "reactivations_per_month": 20}, sql_allowlist={}, glossary="", refresh_minutes=30, timezone="UTC")
REVENUE_ARGS = {"name": "revenue", "start": "2026-10-01", "end": "2026-10-31"}


def make_box():
    return Toolbox(PROFILE, load_catalog(Path("engine/askdata/semantic/metrics.yaml")), tiny_engine(), {},
                   load_report=lambda: LoadReport(NOW), today=lambda: NOW.date(), now=lambda: NOW)


# --- a scripted stand-in for the Anthropic client --------------------------------

def tool_use(name, args, block_id="t1"):
    block = SimpleNamespace(type="tool_use", id=block_id, name=name, input=args)
    return SimpleNamespace(stop_reason="tool_use", content=[block])


def text(words, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=words)])


class FakeClient:
    """Mimics client.beta.messages.create: returns queued responses and records each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    @property
    def calls(self):
        return len(self.requests)

    def create(self, **kwargs):
        # copy the list: the loop keeps appending to the same one
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def ask(client, question="October revenue?", history=None, max_turns=8):
    return answer_question(question, history or [], make_box(), client, "m", "U1", "sys", max_turns=max_turns)


# --- the loop ----------------------------------------------------------------------

def test_loop_runs_tool_then_answers():
    client = FakeClient([tool_use("get_metric", REVENUE_ARGS), text("October revenue was $1,250.")])
    a = ask(client)
    assert a.text == "October revenue was $1,250." and len(a.results) == 1 and a.warning is None
    assert a.tools_used == ["get_metric"]


def test_the_tool_result_goes_back_to_the_model():
    client = FakeClient([tool_use("get_metric", REVENUE_ARGS), text("October revenue was $1,250.")])
    ask(client)
    reply = client.requests[1]["messages"][-1]["content"][0]
    assert reply["type"] == "tool_result" and reply["tool_use_id"] == "t1" and not reply["is_error"]
    assert '"total"' in reply["content"]


def test_tool_error_goes_back_to_the_model_not_up():
    client = FakeClient([tool_use("get_metric", {**REVENUE_ARGS, "name": "revenu"}),
                         text("I can't find a metric with that name.")])
    a = ask(client)
    reply = client.requests[1]["messages"][-1]["content"][0]
    assert reply["is_error"] and "revenue" in reply["content"]
    assert a.text == "I can't find a metric with that name."


def test_ungrounded_number_triggers_one_retry_then_warning():
    client = FakeClient([tool_use("get_metric", REVENUE_ARGS), text("Revenue was $9,999."),
                         text("Revenue was $9,999.")])
    a = ask(client)
    assert a.warning and "9,999" in a.warning and client.calls == 3
    retry_note = client.requests[2]["messages"][-1]["content"]
    assert "9,999" in retry_note
    # Live, the corrected answer began "Here is the answer again, without...": the reader must not see the check.
    assert "do not mention this check" in retry_note.lower()


def test_a_corrected_answer_after_the_retry_has_no_warning():
    client = FakeClient([tool_use("get_metric", REVENUE_ARGS), text("Revenue was $9,999."),
                         text("Revenue was $1,250.")])
    a = ask(client)
    assert a.warning is None and a.text == "Revenue was $1,250."


def test_question_with_no_fit_makes_no_number_claims():
    client = FakeClient([text("I can't answer that: no metric or table covers NPS.")])
    a = ask(client, "What's our NPS?")
    assert a.results == [] and ungrounded_numbers(a.text, []) == []


def test_turn_limit_stops_the_loop():
    client = FakeClient([tool_use("get_metric", REVENUE_ARGS)] * 20)
    a = ask(client, max_turns=3)
    assert "step limit" in a.text and client.calls == 3


def test_a_refusal_is_answered_plainly():
    client = FakeClient([SimpleNamespace(stop_reason="refusal", content=[])])
    a = ask(client)
    assert "can't help" in a.text and a.results == []


def test_history_comes_before_the_question():
    client = FakeClient([text("Yes.")])
    history = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
    ask(client, "And now?", history=history)
    messages = client.requests[0]["messages"]
    assert messages[:2] == history and messages[2] == {"role": "user", "content": "And now?"}


def test_the_request_uses_the_tools_and_the_fallback():
    client = FakeClient([text("Yes.")])
    ask(client)
    request = client.requests[0]
    assert {t["name"] for t in request["tools"]} >= {"get_metric", "monday_report"}
    assert request["system"] == "sys" and request["model"] == "m"
    assert request["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in request["betas"]


def test_every_tool_call_in_one_turn_is_answered_in_one_message():
    turn = SimpleNamespace(stop_reason="tool_use", content=[
        SimpleNamespace(type="tool_use", id="a", name="get_metric", input=REVENUE_ARGS),
        SimpleNamespace(type="tool_use", id="b", name="describe_schema", input={"source": "metrics"})])
    client = FakeClient([turn, text("Done.")])
    a = ask(client)
    replies = client.requests[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in replies] == ["a", "b"] and len(a.results) == 2
