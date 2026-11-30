"""Monthly tabs: a sheet with one tab per month (a hand-kept tracker), loaded as one table."""

from datetime import date
from pathlib import Path

from askdata.config import MonthlyTabSpec, Profile, TabSpec, load_settings
from askdata.semantic.catalog import load_catalog, render_sql
from askdata.sources.cells import tracker_rows
from askdata.sources.sheet import month_tab_names, refresh
from askdata.store import DuckDBEngine
from askdata.tables import SHEET_TABLE_COLUMNS
from fixtures import tiny_engine
from test_sheet import FakeSheets, ROLES_VALUES, PLACEMENTS_VALUES

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
COLUMNS = {"status": "Status", "client": "Client", "role_title": "Role", "candidate": "Candidate",
           "revenue_usd": "Revenue", "talent_partner": "Account manager", "close_date": "Close date"}
SPEC = MonthlyTabSpec(sheet_id="tracker-1", tab_format="%B %Y", table="month_tracker", header_row=1,
                      columns=COLUMNS, months_back=1)
HEADER = ["Month (Please don't delete)", "Status", "Client", "Role", "Candidate", "Candidate Salary or Internal",
          "Fee (based on annual salary)", "Revenue", "Recruiter", "Account manager", "Sales rep", "Close date"]
NOVEMBER_TAB = [
    HEADER,
    ["Nov", "Already Started", "Northwind Retail", "Customer Onboarding Manager", "Candidate 001", 4500, 0.18, 9720, "R", "tp-a", "J", 46337],
    ["Nov", "Pending Offer", "Harbor Foods", "Material Planner", "Candidate 002", 4500, 0.18, 9720, "E", "tp-b", "J"],
    ["", "", "", "", "", "", "Average per placement", 8929],
    ["", "Final Stages"],
    ["Nov", "Final Stages", "Copperleaf Pay", "Deployment Manager", "Candidate 003", 5000, 0.15, 9000, "E", "tp-c", "J"],
    ["Nov", "Dead", "Tidewell", "Account Executive", "X", 4800, 0.18, "n/a", "R", "tp-d", "J"],
    ["", "", "", "", "", "", "", 144731],
]


def test_the_current_and_previous_month_tabs_are_named():
    assert month_tab_names(date(2026, 12, 3), "%B %Y", 1) == [
        (date(2026, 12, 1), "December 2026"), (date(2026, 11, 1), "November 2026")]
    assert month_tab_names(date(2027, 1, 15), "%B %Y", 1)[1] == (date(2026, 12, 1), "December 2026")


def test_tracker_rows_keep_candidates_and_drop_headers_and_totals():
    rows, bad = tracker_rows(NOVEMBER_TAB, SPEC, date(2026, 11, 1))
    assert [r[2] for r in rows] == ["Northwind Retail", "Harbor Foods", "Copperleaf Pay", "Tidewell"]
    first = dict(zip(SHEET_TABLE_COLUMNS["month_tracker"], rows[0]))
    assert first == {"tab_month": date(2026, 11, 1), "status": "Already Started", "client": "Northwind Retail",
                     "role_title": "Customer Onboarding Manager", "candidate": "Candidate 001", "revenue_usd": 9720.0,
                     "talent_partner": "tp-a", "close_date": date(2026, 11, 11)}
    assert rows[3][5] is None and bad == {"revenue_usd": 1}  # "n/a" revenue


def test_a_missing_column_in_the_tab_fails_clearly():
    broken = [HEADER[:7], NOVEMBER_TAB[1][:7]]
    try:
        tracker_rows(broken, SPEC, date(2026, 11, 1))
    except ValueError as error:
        assert "Revenue" in str(error)
    else:
        raise AssertionError("expected a ValueError")


def _profile(monthly=(SPEC,)):
    return Profile(name="t", sheet_id="sheet-1", tabs={"Roles": TabSpec("roles", 5, "role_id"),
                   "Placements": TabSpec("placements", 5, "placement_id")}, targets={}, sql_allowlist={},
                   glossary="", refresh_minutes=30, timezone="UTC", monthly_tabs=monthly)


SETTINGS = load_settings({"ANTHROPIC_API_KEY": "test"})


def test_refresh_loads_the_monthly_tabs_that_exist(monkeypatch):
    monkeypatch.setattr("askdata.sources.sheet._today", lambda zone: date(2026, 11, 27))
    service = FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES, "November 2026": NOVEMBER_TAB})
    engine = DuckDBEngine()
    report = refresh(engine, _profile(), SETTINGS, CATALOG, service=service)  # no October tab: fine
    assert report.error is None and report.rows["month_tracker"] == 4
    assert "month_tracker" not in report.table_errors


def test_a_failing_tracker_does_not_fail_the_whole_refresh(monkeypatch):
    monkeypatch.setattr("askdata.sources.sheet._today", lambda zone: date(2026, 11, 27))
    service = FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES})  # no tracker tab at all
    report = refresh(DuckDBEngine(), _profile(), SETTINGS, CATALOG, service=service)
    assert report.error is None and "November 2026" in report.table_errors["month_tracker"]


def test_confirmed_final_stages_adds_pending_offers_and_final_stages_of_the_month():
    rows = tiny_engine().query(render_sql(CATALOG["confirmed_final_stages"], {"end": date(2026, 10, 23)}, "duckdb"))
    assert rows[0]["value"] == 2000 and rows[0]["candidates"] == 2


def test_confirmed_final_stages_reads_the_tab_of_the_as_of_month():
    rows = tiny_engine().query(render_sql(CATALOG["confirmed_final_stages"], {"end": date(2026, 11, 20)}, "duckdb"))
    assert rows[0]["value"] == 700
