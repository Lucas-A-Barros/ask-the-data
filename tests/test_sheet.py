from dataclasses import replace
from datetime import date
from pathlib import Path

import httplib2
from googleapiclient.errors import HttpError

from askdata.config import Profile, TabSpec, load_settings
from askdata.semantic.catalog import load_catalog
from askdata.sources.cells import rows_from_values
from askdata.sources.reconcile import reconcile_revenue
from askdata.sources.sheet import refresh
from askdata.store import DuckDBEngine
from fixtures import tiny_engine

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
ROLES_SPEC = TabSpec("roles", 5, "role_id")


# --- rows_from_values: turning a tab's cells into clean rows -----------------

def test_blank_formula_rows_are_dropped():
    values = [[], [], [], [], ["role_id", "client", "request_date", "expected_payout_usd"],
              ["R1", "A", 46300, 12000], ["", "", "", ""], [None, None], ["R2", "B", 46301, "n/a"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert [r[0] for r in rows] == ["R1", "R2"]
    assert rows[0][2] == date(2026, 10, 5)
    assert rows[1][3] is None and bad == {"expected_payout_usd": 1}


def test_short_rows_are_padded():
    # The Sheets API leaves off trailing empty cells, so rows come back short.
    values = [[], [], [], [], ["role_id", "client", "request_date", "notes"], ["R1", "A"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert rows == [("R1", "A", None, None)]


def test_long_rows_are_cut_to_the_header():
    values = [[], [], [], [], ["role_id", "client"], ["R1", "A", "stray", "cells"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert cols == ["role_id", "client"]
    assert rows == [("R1", "A")]


def test_empty_text_cells_become_null():
    values = [[], [], [], [], ["role_id", "client", "notes"], ["R1", "A", "   "]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert rows[0][2] is None


def test_columns_with_a_blank_header_are_dropped():
    values = [[], [], [], [], ["role_id", "", "client"], ["R1", "junk", "A"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert cols == ["role_id", "client"]
    assert rows == [("R1", "A")]


def test_money_written_as_text_is_read_as_a_number():
    values = [[], [], [], [], ["role_id", "usd_revenue", "profit"], ["R1", "$1,200.50", "300"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert rows[0][1:] == (1200.5, 300.0) and bad == {}


def test_every_date_column_style_is_converted():
    header = ["role_id", "closed_date", "date_invoiced", "bill_start", "bill_end"]
    values = [[], [], [], [], header, ["R1", 46300, 46301, 46300, "2026-10-06"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert rows[0][1:] == (date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 5), date(2026, 10, 6))


def test_a_date_that_is_not_a_date_becomes_null_and_is_counted():
    values = [[], [], [], [], ["role_id", "closed_date"], ["R1", "TBD"]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert rows[0][1] is None and bad == {"closed_date": 1}


def test_month_names_become_month_numbers():
    # The RPO and Staffing tabs write the month as "August"; the metrics need 8.
    values = [[], [], [], [], ["role_id", "month", "year"], ["M1", "August", 2025], ["M2", 9, 2025]]
    cols, rows, bad = rows_from_values(values, ROLES_SPEC)
    assert [r[1] for r in rows] == [8, 9]


def test_a_tab_without_its_header_row_fails_clearly():
    try:
        rows_from_values([["role_id"]], ROLES_SPEC)
    except ValueError as error:
        assert "row 5" in str(error)
    else:
        raise AssertionError("expected a ValueError")


# --- refresh: loading every tab into the engine ------------------------------

ROLES_VALUES = [[], [], [], [], ["role_id", "client", "request_date"],
                ["R1", "A", 46300], ["R2", "B", 46301]]
PLACEMENTS_VALUES = [[], [], [], [], ["placement_id", "closed_date", "usd_revenue"],
                     ["P1", 46300, 1000], ["P2", 46301, "oops"]]


class FakeSheets:
    """Stands in for the Google Sheets client: spreadsheets().values().get(...).execute()."""

    def __init__(self, tabs: dict[str, list[list]]):
        self.tabs = tabs
        self.failing = False
        self._range = None

    def spreadsheets(self):
        return self

    def values(self):
        return self

    def get(self, spreadsheetId, range, valueRenderOption, dateTimeRenderOption):
        assert valueRenderOption == "UNFORMATTED_VALUE"
        self._range = range
        return self

    def execute(self):
        if self.failing:
            raise HttpError(httplib2.Response({"status": 503}), b"The service is unavailable.")
        tab = self._range.strip("'").replace("''", "'")
        return {"values": self.tabs[tab]}


def _profile(revenue_tab=None) -> Profile:
    return Profile(
        name="test", sheet_id="sheet-1",
        tabs={"Roles": TabSpec("roles", 5, "role_id"), "Placements": TabSpec("placements", 5, "placement_id")},
        targets={}, sql_allowlist={}, glossary="", refresh_minutes=30, timezone="UTC",
        revenue_tab=revenue_tab)


SETTINGS = load_settings({"ANTHROPIC_API_KEY": "test"})


def test_refresh_loads_every_tab_and_counts_bad_cells():
    engine = DuckDBEngine()
    service = FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES})
    report = refresh(engine, _profile(), SETTINGS, CATALOG, service=service)
    assert report.error is None
    assert report.rows == {"roles": 2, "placements": 2}
    assert report.bad_cells == {"roles": {}, "placements": {"usd_revenue": 1}}
    assert engine.query("select count(*) as n from roles")[0]["n"] == 2


def test_refresh_loads_the_profiles_internal_clients():
    engine = DuckDBEngine()
    profile = replace(_profile(), internal_clients=("Our Team",))
    refresh(engine, profile, SETTINGS, CATALOG, service=FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES}))
    assert engine.query("select client from internal_clients") == [{"client": "Our Team"}]


def test_refresh_keeps_old_data_on_api_error():
    engine = DuckDBEngine()
    service = FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES})
    refresh(engine, _profile(), SETTINGS, CATALOG, service=service)
    service.failing = True
    report = refresh(engine, _profile(), SETTINGS, CATALOG, service=service)
    assert report.error and "503" in report.error
    assert engine.query("select count(*) as n from roles")[0]["n"] == 2


def test_refresh_without_credentials_says_so():
    report = refresh(DuckDBEngine(), _profile(), SETTINGS, CATALOG)
    assert "GOOGLE_CREDENTIALS_FILE" in report.error


def test_refresh_reconciles_against_the_revenue_tab_when_the_profile_names_one():
    engine = DuckDBEngine()
    service = FakeSheets({"Roles": ROLES_VALUES, "Placements": PLACEMENTS_VALUES, "Revenue": [["nothing here"]]})
    report = refresh(engine, _profile(revenue_tab="Revenue"), SETTINGS, CATALOG, service=service)
    assert report.error is None
    assert report.reconciliation  # the grid has no sections, so there is something to report


# --- reconcile_revenue: the agent's numbers against the Revenue tab ----------

MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]


def _section(title: str, values_by_month: dict[int, float]) -> list[list]:
    rows = [[title], ["Month", 2025.0, 2026.0]]
    for number, name in enumerate(MONTHS, start=1):
        rows.append([name, 0, values_by_month.get(number, 0)])
    rows.append(["Total / YTD", 0, sum(values_by_month.values())])
    return rows


def _grid(contingency_oct: float) -> list[list]:
    # tiny_engine() has September and October 2026 data for each service.
    return ([["Revenue by month, year over year"], []]
            + _section("Contigency", {9: 500, 10: contingency_oct}) + [[]]
            + _section("Staffing", {9: 100, 10: 200}) + [[]]
            + _section("RPO", {9: 40, 10: 50}))


def test_reconcile_is_clean_when_every_month_matches():
    assert reconcile_revenue(tiny_engine(), CATALOG, _grid(1000), 2026) == []


def test_reconcile_reports_only_months_that_differ():
    assert reconcile_revenue(tiny_engine(), CATALOG, _grid(1500), 2026) == [
        "Revenue tab and agent differ for 2026-10 contingency: tab 1500, agent 1000"]


def test_reconcile_says_when_a_section_or_year_is_missing():
    messages = reconcile_revenue(tiny_engine(), CATALOG, _grid(1000), 2027)
    assert messages == [f"Revenue tab has no 2027 column in the '{service}' section."
                        for service in ("contingency", "staffing", "rpo")]
