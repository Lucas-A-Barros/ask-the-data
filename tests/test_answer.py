from datetime import date

from askdata.answer import AgentAnswer, build_system_prompt, format_answer, numbers_in, ungrounded_numbers
from askdata.config import Profile
from askdata.tools import ToolResult

REVENUE = ToolResult(True, {"value": 127350.2, "pct": 31.8}, "Master Dash", "Revenue by closed date.",
                     "2026-11-20 (data refreshed 2026-11-27 09:00)", [])
PROFILE = Profile(name="t", sheet_id=None, tabs={}, targets={"quarter_revenue_usd": 400000,
                  "reactivations_per_month": 20}, sql_allowlist={}, glossary="Say Talent Partner. Say Latin America.",
                  refresh_minutes=30, timezone="America/Sao_Paulo")


# --- reading numbers out of text ---------------------------------------------

def test_numbers_in_reads_money_percent_and_suffixes():
    assert numbers_in("$127,350 is 31.8% of $400K, up 1.2M") == [127350, 31.8, 400000, 1200000]


def test_numbers_in_skips_dates_years_and_labels():
    assert numbers_in("As of Nov 20, 2026 (2026-11-20), Q4 week 47: 9 roles") == [9]


def test_numbers_grounding_handles_formats():
    r = [REVENUE]
    assert ungrounded_numbers("$127,350 (31.8% of the $400,000 target) as of Nov 20, 2026", r,
                              targets=[400000, 20]) == []
    assert ungrounded_numbers("about $127K", r) == []
    assert ungrounded_numbers("$190,000", r) == ["190,000"]


def test_a_count_of_listed_rows_is_grounded():
    rows = ToolResult(True, {"rows": [{"client": "A"}, {"client": "B"}, {"client": "C"}]}, "s", "h", "a", [])
    assert ungrounded_numbers("3 new clients this week", [rows]) == []


def test_numbers_in_caveats_are_grounded():
    r = ToolResult(True, {"value": 1}, "s", "h", "a", ["80 cells in roles could not be read."])
    assert ungrounded_numbers("Note: 80 cells could not be read.", [r]) == []


def test_targets_are_always_allowed():
    assert ungrounded_numbers("The target is 20 roles and $400,000.", [], targets=[400000, 20]) == []


def test_model_arithmetic_is_caught():
    split = ToolResult(True, {"rows": [{"service": "contingency", "value": 800.0},
                                       {"service": "total", "value": 1000.0}]}, "s", "h", "a", [])
    assert ungrounded_numbers("Contingency was 80% of revenue", [split]) == ["80%"]


def test_numbers_the_model_wrote_itself_are_not_grounding():
    # The SQL it sent is echoed back, and a failed call repeats its input: neither is data.
    free_sql = ToolResult(ok=True, data={"rows": [{"n": 4}], "sql": "select count(*) as n from p where fee > 250000"})
    failed = ToolResult(ok=False, caveats=["The start date 2026-12-31 is after the end date; got months=42."])
    assert ungrounded_numbers("4 placements above $250,000", [free_sql]) == ["250,000"]
    assert ungrounded_numbers("It was 42.", [failed]) == ["42"]


def test_an_answer_without_numbers_is_grounded():
    assert ungrounded_numbers("I can't answer that: no metric or table covers NPS.", []) == []


# --- the footer ------------------------------------------------------------------

def test_format_answer_footer_comes_from_results():
    out = format_answer(AgentAnswer("x", [REVENUE], None))
    assert out.startswith("x\n")
    assert "_Source:_ Master Dash" in out and "_How:_ Revenue by closed date." in out
    assert "_As of:_ 2026-11-20" in out and "_Caveats:_" not in out


def test_caveats_list_the_warning_first_and_skip_failed_tools():
    failed = ToolResult(False, caveats=["There is no metric called 'revenu'."])
    with_caveat = ToolResult(True, {"value": 1}, "Master Dash", "h", "a", ["Directional: under 60 days."])
    out = format_answer(AgentAnswer("x", [failed, with_caveat], "These numbers are not in the tool results: 9"))
    caveats = out.split("_Caveats:_")[1]
    assert caveats.index("not in the tool results") < caveats.index("Directional")
    assert "revenu" not in out


def test_free_sql_shows_the_query():
    sql = ToolResult(True, {"rows": [], "sql": "select 1"}, "loaded data", "Free SQL ...", "now", [])
    assert "_How:_ Free SQL: `select 1`" in format_answer(AgentAnswer("x", [sql], None))


def test_sources_are_listed_once():
    out = format_answer(AgentAnswer("x", [REVENUE, REVENUE], None))
    assert "_Source:_ Master Dash\n" in out


def test_a_schema_lookup_alone_gives_no_footer():
    # Live: "What's our NPS?" only read the schema, and the reply showed an empty How and As of.
    schema = ToolResult(True, {"tables": {"roles": ["role_id"]}}, "loaded data", "", "",
                        ['["*"] means every column.'])
    assert format_answer(AgentAnswer("I can't give you an NPS.", [schema], None)) == "I can't give you an NPS."


def test_no_tool_results_means_no_footer():
    assert format_answer(AgentAnswer("I can't answer that.", [], None)) == "I can't answer that."


# --- the system prompt ------------------------------------------------------------

def test_the_engine_prompt_names_no_profile_specific_terms():
    # Internal service names belong to a profile's glossary, not to the engine.
    assert "contingency" not in build_system_prompt(PROFILE, "revenue: ...", date(2026, 11, 28))


def test_system_prompt_contains_rules_and_catalog():
    s = build_system_prompt(PROFILE, "revenue: ...", date(2026, 11, 28))
    for needle in ["Talent Partner", "Latin America", "revenue:", "2026-11-28", "cannot answer",
                   "400,000", "Friday", "America/Sao_Paulo"]:
        assert needle in s, needle
