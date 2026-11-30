"""The tool-calling loop: question in, grounded answer out.

Plain Messages API tool use, no agent framework:
  1. send the question, the conversation so far and the tool definitions
  2. if the model asks for tools, run each through Toolbox.call and send the
     results back (a failed tool goes back as an error the model can explain)
  3. when the model answers in text, check every number in it against the
     tool results; if some are not there, ask once more, then add a warning
  4. stop after max_turns model calls, whatever happens

The model's whole reply goes back into the conversation unchanged: it can
hold thinking blocks between tool calls, and the API expects them back.
"""

from askdata.answer import AgentAnswer, ungrounded_numbers
from askdata.tools import Toolbox

MAX_TOKENS = 16000
EFFORT = "medium"  # several tool calls, short answers
# If a safety check declines a question, the API retries it on a fallback model in the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
STEP_LIMIT_TEXT = "I couldn't finish this within my step limit. Try a narrower question."
REFUSAL_TEXT = "I can't help with that request."


def _ask_model(client, model: str, system: str, tools: list[dict], messages: list[dict]):
    return client.beta.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=system,
        tools=tools,
        messages=messages,
        output_config={"effort": EFFORT},
        cache_control={"type": "ephemeral"},  # the system prompt and tools repeat on every call
        betas=[FALLBACK_BETA],
        fallbacks="default",
    )


def _text_of(response) -> str:
    return "\n".join(block.text for block in response.content if block.type == "text").strip()


def answer_question(question: str, history: list[dict], toolbox: Toolbox, client, model: str, user: str,
                    system: str, max_turns: int = 8) -> AgentAnswer:
    messages = [*history, {"role": "user", "content": question}]
    results = []
    tools_used = []
    targets = list(toolbox.profile.targets.values())
    retried = False

    for _ in range(max_turns):
        response = _ask_model(client, model, system, toolbox.specs(), messages)
        if response.stop_reason == "refusal":
            return AgentAnswer(REFUSAL_TEXT, results, None, tools_used)
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [block for block in response.content if block.type == "tool_use"]
        if tool_calls:
            replies = []
            for call in tool_calls:
                result = toolbox.call(call.name, call.input, user)
                results.append(result)
                tools_used.append(call.name)
                replies.append({"type": "tool_result", "tool_use_id": call.id,
                                "content": result.to_json(), "is_error": not result.ok})
            messages.append({"role": "user", "content": replies})  # all results in one message
            continue
        if response.stop_reason == "pause_turn":
            continue  # the model paused a long turn; sending the conversation back resumes it

        text = _text_of(response)
        missing = ungrounded_numbers(text, results, targets)
        if not missing:
            return AgentAnswer(text, results, None, tools_used)
        if retried:
            warning = (f"These numbers are not in the tool results: {', '.join(missing)}. "
                       f"Check them before using them.")
            return AgentAnswer(text, results, warning, tools_used)
        retried = True
        messages.append({"role": "user", "content": (
            f"These numbers are not in the tool results: {', '.join(missing)}. "
            f"Use a tool to get them, or remove them from the answer. Then write the whole answer again "
            f"for the person who asked. Do not mention this check or that the answer was corrected.")})

    return AgentAnswer(STEP_LIMIT_TEXT, results, None, tools_used)
