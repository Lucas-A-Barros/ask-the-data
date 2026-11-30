"""What the agent says, and the checks on it.

Three jobs:
  build_system_prompt  the model's standing instructions
  ungrounded_numbers   every number in an answer must come from a tool result;
                       this finds the ones that do not (the model's own arithmetic,
                       a misremembered figure, a hallucination)
  format_answer        the answer plus a footer (source, how, as-of, caveats)
                       built in code from the tool results, so it cannot be invented
"""

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date

from askdata.config import Profile
from askdata.tools import ToolResult, unique

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
# Parts of a text that contain digits but are not quantities: dates and week labels.
_NOT_QUANTITIES = re.compile("|".join([
    r"\b\d{4}-\d{2}-\d{2}\b",                                        # 2026-11-20
    rf"\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?",     # Nov 20, 2026
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}(?:,?\s+\d{{4}})?",  # 20 November
    r"\bweeks?\s+\d{1,2}\b",                                         # week 47
]), re.IGNORECASE)
# A number as people write it: $1,250  31.8%  127K  1.2M  9
_NUMBER = re.compile(
    r"(?<![\w.,])\$?(?P<whole>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<decimals>\d+))?"
    r"(?:\s?(?P<suffix>k|m|million|thousand)\b)?(?P<percent>%?)",
    re.IGNORECASE)
_MULTIPLIERS = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000}
YEARS = range(2020, 2031)


@dataclass
class AgentAnswer:
    text: str
    results: list[ToolResult]
    warning: str | None
    tools_used: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Quantity:
    value: float
    step: float  # the precision shown: 1 for "1,250", 0.1 for "31.8", 1000 for "127K"
    shown: str  # as written, without the currency sign
    is_percent: bool


def _quantities(text: str) -> list[_Quantity]:
    found = []
    for match in _NUMBER.finditer(_NOT_QUANTITIES.sub(" ", text)):
        decimals = match.group("decimals") or ""
        suffix = (match.group("suffix") or "").lower()
        multiplier = _MULTIPLIERS.get(suffix, 1)
        number = float(match.group("whole").replace(",", "") + ("." + decimals if decimals else ""))
        if not decimals and not suffix and not match.group("percent") and number in YEARS:
            continue  # a year on its own, such as "in 2026"
        found.append(_Quantity(
            value=round(number * multiplier, 6),
            step=10 ** -len(decimals) * multiplier,
            shown=match.group(0).lstrip("$"),
            is_percent=bool(match.group("percent"))))
    return found


def numbers_in(text: str) -> list[float]:
    """The quantities in a text, leaving out dates, week numbers and bare years."""
    return [q.value for q in _quantities(text)]


def _list_lengths(value: object) -> list[int]:
    """How many items each list in a result holds ("3 new clients" counts the rows)."""
    if isinstance(value, list):
        lengths = [len(value)]
        for item in value:
            lengths.extend(_list_lengths(item))
        return lengths
    if isinstance(value, dict):
        lengths = []
        for item in value.values():
            lengths.extend(_list_lengths(item))
        return lengths
    return []


def _allowed_numbers(results: list[ToolResult], targets: list[float]) -> list[float]:
    allowed = list(targets)
    # A failed call and the SQL the model sent only repeat what the model wrote: they ground nothing.
    for result in (r for r in results if r.ok):
        data = {key: value for key, value in result.data.items() if key != "sql"}
        allowed.extend(numbers_in(replace(result, data=data).to_json()))
        allowed.extend(_list_lengths(data))
    return allowed


def ungrounded_numbers(text: str, results: list[ToolResult], targets: list[float] | tuple = ()) -> list[str]:
    """Numbers in text that no tool result contains, at the precision they are written."""
    allowed = _allowed_numbers(results, list(targets))
    missing = []
    for quantity in _quantities(text):
        tolerance = quantity.step / 2 + 1e-9
        grounded = any(abs(number - quantity.value) <= tolerance for number in allowed)
        if not grounded and quantity.is_percent:  # a share stored as 0.318, shown as 31.8%
            grounded = any(abs(number * 100 - quantity.value) <= tolerance for number in allowed)
        if not grounded:
            missing.append(quantity.shown)
    return missing


# --- the footer --------------------------------------------------------------------

def format_answer(answer: AgentAnswer) -> str:
    """The answer text, then source, how, as-of and caveats from the successful tool results.

    Only results that carry data count (they say how they were worked out); a schema
    lookup alone gives no footer.
    """
    ok = [r for r in answer.results if r.ok and r.how]
    caveats = ([answer.warning] if answer.warning else []) + unique(c for r in ok for c in r.caveats)
    lines = [answer.text]
    if ok:
        last = ok[-1]
        free_sql = next((r for r in reversed(ok) if "sql" in r.data), None)
        how = f"Free SQL: `{free_sql.data['sql']}`" if free_sql else last.how
        lines += ["", f"_Source:_ {', '.join(unique(r.source for r in ok if r.source))}",
                  f"_How:_ {how}", f"_As of:_ {last.as_of}"]
    if caveats:
        if not ok:
            lines.append("")
        lines.append("_Caveats:_")
        lines += [f"• {c}" for c in caveats]
    return "\n".join(lines)


# --- the system prompt ---------------------------------------------------------------

def build_system_prompt(profile: Profile, catalog_text: str, today: date) -> str:
    targets = profile.targets
    revenue_target = targets.get("quarter_revenue_usd")
    reactivation_target = targets.get("reactivations_per_month")
    target_lines = []
    if revenue_target:
        target_lines.append(f"- Quarterly revenue target: ${revenue_target:,.0f}.")
    if reactivation_target:
        target_lines.append(f"- Reactivations target: {reactivation_target:,.0f} roles per month.")

    return "\n".join([
        "You are a data analyst for the operations team. You answer questions about the business's "
        "own data: roles, placements, revenue, clients and the candidate pipeline. You can only read "
        "data; you never change anything.",
        "",
        f"Today is {today.isoformat()}. Dates and weeks are in {profile.timezone}.",
        "- A week runs Monday to Sunday. \"This week's numbers\" means the week closed by the most recent "
        "Friday, and the as-of date is that Friday.",
        "- The quarter starts on the first day of January, April, July or October.",
        *target_lines,
        "",
        "Rules:",
        "1. Every number you state must come from a tool result in this conversation. Do no arithmetic "
        "of your own: no sums, differences, shares or growth rates the tools did not return. If you need "
        "a number the tools do not give, say so. Write every number as digits (3 clients, not three "
        "clients), so each one can be checked. Round dollar amounts to whole dollars ($217,382, not "
        "$217,381.53).",
        "2. Use a defined metric (get_metric or monday_report) before free SQL. Use run_readonly_sql only "
        "when no metric answers the question, and call describe_schema first to see the columns.",
        "3. If you cannot answer, say plainly what you cannot answer and why. Never guess.",
        "4. Do not say the client lifecycle system (touches, campaigns, signals) caused any result. You "
        "may report what happened alongside it, not that it made it happen.",
        "5. When a result carries a 'check the data first' caveat, do not celebrate the number: say it "
        "needs checking.",
        ("6. Wording: " + " ".join(profile.glossary.split())) if profile.glossary else "6. Use plain words.",
        "",
        "Metrics you can ask for (read their definitions before choosing):",
        catalog_text,
        "",
        "Answer in two to four sentences, with the numbers people asked for and the one thing to watch. "
        "Do not repeat the source, the method, the as-of date or the caveats: a footer built from the "
        "tool results adds them under your answer.",
    ])
