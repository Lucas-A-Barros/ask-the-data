import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from askdata.config import Profile
from askdata.semantic.catalog import load_catalog
from askdata.sources.postgres import PostgresSource
from askdata.load_report import LoadReport
from askdata.store import DuckDBEngine
from askdata.tools import ToolResult, Toolbox, most_recent_friday, quarter_start, week_bounds
from fixtures import tiny_engine

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
PROFILE = Profile(
    name="test", sheet_id=None,
    tabs={}, targets={"quarter_revenue_usd": 400000, "reactivations_per_month": 20},
    sql_allowlist={"platform": {"positions": ["*"]}}, glossary="", refresh_minutes=30, timezone="UTC")


def never_connect(dsn):
    raise AssertionError("the database must not be reached")


def make_box(engine=None, load_report=None, now=NOW, tmp_path=Path("logs")):
    platform = PostgresSource("platform", "postgresql://x", PROFILE.sql_allowlist["platform"],
                              tmp_path / "q.jsonl", connect=never_connect)
    report = LoadReport(loaded_at=now - timedelta(minutes=5))
    return Toolbox(PROFILE, CATALOG, engine or tiny_engine(), {"platform": platform},
                   load_report=load_report or (lambda: report),
                   today=lambda: now.date(), now=lambda: now)


@pytest.fixture
def box(tmp_path):
    return make_box(tmp_path=tmp_path)


# --- get_metric ---------------------------------------------------------------

def test_get_metric_returns_value_source_how_asof(box):
    r = box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"})
    assert r.ok and r.data["rows"][-1] == {"service": "total", "value": 1250}
    assert r.source == "Master Dash" and "2026-10-31" in r.as_of and r.how


def test_the_answer_says_when_the_data_was_refreshed(box):
    r = box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"})
    assert "refreshed 2026-11-28 11:55" in r.as_of


def test_a_scalar_metric_also_gives_its_value(box):
    r = box.get_metric("placements_count", {"start": "2026-10-01", "end": "2026-10-31"})
    assert r.data["value"] == 1


def test_unknown_metric_suggests_names(box):
    r = box.get_metric("revenu", {"start": "2026-10-01", "end": "2026-10-31"})
    assert not r.ok and "revenue" in r.caveats[0]


def test_bad_date_is_a_result_not_a_crash(box):
    r = box.call("get_metric", {"name": "revenue", "start": "October", "end": "x"}, "U1")
    assert not r.ok and "YYYY-MM-DD" in r.caveats[0]


def test_start_after_end_is_refused(box):
    r = box.get_metric("revenue", {"start": "2026-10-31", "end": "2026-10-01"})
    assert not r.ok


def test_stale_or_failed_refresh_shows_as_caveat(tmp_path):
    old = NOW - timedelta(hours=3)
    box = make_box(load_report=lambda: LoadReport(old, {}, {}, {}, "Sheets API 503"), tmp_path=tmp_path)
    caveats = box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"}).caveats
    assert any("503" in c for c in caveats)
    assert any("180 minutes old" in c for c in caveats)


def test_unreadable_cells_are_mentioned_only_for_tables_the_metric_reads(tmp_path):
    report = LoadReport(NOW, {}, {"placements": {"usd_revenue": 3, "start_date": 9}, "clients": {"region": 7}}, {}, None)
    box = make_box(load_report=lambda: report, tmp_path=tmp_path)
    caveats = box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"}).caveats
    assert any("3 cells in placements.usd_revenue" in c for c in caveats)
    assert not any("start_date" in c for c in caveats)  # a column revenue does not read
    assert not any("clients" in c for c in caveats)


def test_a_table_that_failed_to_refresh_is_mentioned(tmp_path):
    report = LoadReport(NOW, table_errors={"roles": "connection refused"})
    box = make_box(load_report=lambda: report, tmp_path=tmp_path)
    caveats = box.get_metric("new_roles", {"start": "2026-10-01", "end": "2026-10-31"}).caveats
    assert any("roles" in c and "connection refused" in c for c in caveats)


def test_reconciliation_problems_are_caveats(tmp_path):
    report = LoadReport(NOW, reconciliation={"revenue": ["Revenue tab and agent differ for 2026-10 rpo: tab 60, agent 50"]})
    box = make_box(load_report=lambda: report, tmp_path=tmp_path)
    assert any("differ" in c for c in box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"}).caveats)


def test_while_the_first_load_runs_the_data_tools_say_so(tmp_path):
    box = make_box(load_report=lambda: LoadReport(NOW, loading=True), tmp_path=tmp_path)
    calls = [("get_metric", {"name": "revenue", "start": "2026-10-01", "end": "2026-10-31"}),
             ("monday_report", {}),
             ("describe_schema", {"source": "data"}),
             ("run_readonly_sql", {"source": "data", "sql": "select 1"})]
    for name, args in calls:
        r = box.call(name, args, "U1")
        assert not r.ok and "still loading" in r.caveats[0], name


def test_while_the_first_load_runs_the_catalog_is_still_there(tmp_path):
    box = make_box(load_report=lambda: LoadReport(NOW, loading=True), tmp_path=tmp_path)
    assert box.call("describe_schema", {"source": "metrics"}, "U1").ok


def test_the_metrics_own_caveat_is_included(box):
    r = box.get_metric("reactivations", {"start": "2026-10-01", "end": "2026-10-31"})
    assert any("Reactivated - On Hold" in c for c in r.caveats)


def test_a_record_month_gets_the_first_instinct_flag(tmp_path):
    engine = DuckDBEngine()
    months = [date(2026, m, 15) for m in range(3, 11)]  # March to October: 100 each
    placements = [(f"P{i}", d, 100.0, False, True) for i, d in enumerate(months)]
    placements.append(("BIG", date(2026, 11, 10), 1000.0, False, True))
    engine.load_table("placements", ["placement_id", "closed_date", "usd_revenue", "is_retainer",
                                     "is_placement_event"], placements)
    # one zero row each, so the columns get number types (an empty table is all text)
    engine.load_table("staffing_months", ["staffing_month_id", "month", "year", "profit"], [("S0", 1, 2020, 0.0)])
    engine.load_table("rpo_months", ["rpo_month_id", "month", "year", "monthly_fee_usd"], [("M0", 1, 2020, 0.0)])
    box = make_box(engine=engine, tmp_path=tmp_path)
    november = box.get_metric("revenue", {"start": "2026-11-01", "end": "2026-11-30"})
    assert any("check the data first" in c for c in november.caveats)
    quarter = box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-11-30"})  # two months: not compared
    assert not any("check the data first" in c for c in quarter.caveats)


def test_a_snapshot_metric_ignores_the_dates(box):
    r = box.get_metric("pipeline_value", {"end": "2026-10-31"})
    assert r.ok and r.data["rows"][0]["open_roles"] == 5
    assert "as of 2026-10-31" not in r.how and "snapshot" in r.how


def test_a_metric_with_a_months_parameter(box):
    r = box.call("get_metric", {"name": "clients_without_role_in_months", "end": "2027-06-30", "months": 6}, "U1")
    assert r.ok and [row["client"] for row in r.data["rows"]] == ["Borealis", "Acme"]


def test_a_missing_months_parameter_is_explained(box):
    r = box.get_metric("clients_without_role_in_months", {"end": "2027-06-30"})
    assert not r.ok and "months" in r.caveats[0]


def test_the_months_parameter_is_in_the_tool_definition(box):
    spec = next(s for s in box.specs() if s["name"] == "get_metric")
    assert spec["input_schema"]["properties"]["months"]["type"] == "integer"


def test_a_snapshot_metric_is_as_of_now(box):
    r = box.get_metric("pipeline_value", {"end": "2026-10-31"})
    assert r.as_of.startswith("now (")


def test_an_internal_fault_is_not_blamed_on_the_arguments(tmp_path):
    # A metric that returns no "value" column once made call() say "needs the argument 'value'".
    from askdata.semantic.catalog import Metric
    broken = Metric(name="broken", description="d", source="s", sql="select 1 as n", params=(), unit="count",
                    kind="scalar", freshness="event", history_sql=None, caveat=None)
    box = make_box(tmp_path=tmp_path)
    box.catalog = {"broken": broken}
    caveat = box.call("get_metric", {"name": "broken"}, "U1").caveats[0]
    assert "needs the argument" not in caveat and "failed" in caveat


def test_a_missing_required_argument_is_named(box):
    assert "sql" in box.call("run_readonly_sql", {"source": "data"}, "U1").caveats[0]


def test_access_rule_is_consulted(box, monkeypatch):
    monkeypatch.setattr("askdata.tools.can_see", lambda u, m: False)
    assert not box.get_metric("revenue", {"start": "2026-10-01", "end": "2026-10-31"}, user="U1").ok


# --- monday_report ------------------------------------------------------------

def test_monday_report_shape_and_dates(box):
    r = box.monday_report("2026-11-20")
    assert r.data["revenue_target"] == 400000 and r.data["reactivations_target"] == 20
    assert set(r.data) >= {"as_of", "revenue_qtd", "revenue_pct_of_target", "confirmed_final_stages",
                           "projected_closures", "reactivations_mtd", "reactivations", "new_clients_week"}


def test_monday_report_numbers(box):
    # As of Friday Oct 23: revenue reads the revenue tracker, as the weekly report does,
    # where only Candidate C (Already Started, closed Oct 22) has closed; one
    # reactivation (Oct 12); Acme's first role was Oct 5, so the week of Oct 19 has no new client.
    r = box.monday_report("2026-10-23")
    assert r.data["revenue_qtd"] == 800
    assert r.data["revenue_pct_of_target"] == 0.2
    assert r.data["reactivations_mtd"] == 1
    assert r.data["reactivations_to_go"] == 19  # worked out here, so the model never subtracts
    assert r.data["revenue_to_go"] == 399200
    assert r.data["new_clients_week"] == []
    assert r.data["week"] == ["2026-10-19", "2026-10-25"]


def test_monday_report_defaults_to_the_last_friday(box):
    assert box.monday_report().data["as_of"] == "2026-11-27"  # NOW is Saturday Nov 28


def test_monday_report_says_which_figures_are_missing(box):
    r = box.monday_report("2026-11-20")
    assert r.data["projected_closures"] is None
    assert any("projected_closures" in c for c in r.caveats)


def test_monday_report_takes_final_stages_from_the_month_tracker(box):
    r = box.monday_report("2026-11-20")
    assert r.data["confirmed_final_stages"] == 700
    assert any("Estimate" in c for c in r.caveats)


# --- describe_schema and run_readonly_sql -------------------------------------

def test_describe_metrics_lists_the_catalog(box):
    r = box.describe_schema("metrics")
    assert r.ok and "revenue" in r.data["text"]


def test_describe_a_database_lists_allowed_tables(box):
    assert box.describe_schema("platform").data["tables"] == {"positions": ["*"]}


def test_describe_data_lists_the_loaded_tables(box):
    tables = box.describe_schema("data").data["tables"]
    assert "usd_revenue" in tables["placements"]


def test_describe_an_unknown_source(box):
    r = box.describe_schema("salesforce")
    assert not r.ok and "data" in r.caveats[0]


def test_run_readonly_sql_refusal_is_readable(box):
    r = box.run_readonly_sql("platform", "delete from positions")
    assert not r.ok and "SELECT" in r.caveats[0]


def test_run_readonly_sql_on_the_loaded_data(box):
    r = box.run_readonly_sql("data", "select client, count(*) as n from roles group by client order by client")
    assert r.ok and r.data["rows"][0] == {"client": "Acme", "n": 3}
    assert "loaded data" in r.source


def test_free_sql_on_the_loaded_data_is_guarded_too(box):
    r = box.run_readonly_sql("data", "drop table roles")
    assert not r.ok
    assert box.run_readonly_sql("data", "select count(*) as n from roles").data["rows"][0]["n"] == 7


# --- call, specs, dates -------------------------------------------------------

def test_call_never_raises(box):
    r = box.call("no_such_tool", {}, "U1")
    assert not r.ok and "no_such_tool" in r.caveats[0]
    assert not box.call("get_metric", {}, "U1").ok  # missing arguments


def test_results_serialise_to_json(box):
    r = box.get_metric("new_clients", {"start": "2026-10-01", "end": "2026-10-31"})
    assert json.loads(r.to_json())["data"]["rows"][0]["client"] == "Acme"


def test_specs_are_valid_tool_definitions(box):
    specs = box.specs()
    assert {s["name"] for s in specs} == {"get_metric", "monday_report", "describe_schema", "run_readonly_sql"}
    for s in specs:
        assert {"name", "description", "input_schema"} <= set(s)
    metric_spec = next(s for s in specs if s["name"] == "get_metric")
    assert "revenue" in metric_spec["input_schema"]["properties"]["name"]["enum"]


def test_most_recent_friday_and_week_bounds():
    assert most_recent_friday(date(2026, 11, 28)) == date(2026, 11, 27)
    assert most_recent_friday(date(2026, 11, 27)) == date(2026, 11, 27)
    assert most_recent_friday(date(2026, 11, 26)) == date(2026, 11, 20)
    assert week_bounds(date(2026, 11, 20)) == (date(2026, 11, 16), date(2026, 11, 22))


def test_quarter_start():
    assert quarter_start(date(2026, 11, 20)) == date(2026, 10, 1)
    assert quarter_start(date(2026, 3, 31)) == date(2026, 1, 1)


def test_tool_result_defaults():
    r = ToolResult(ok=False, caveats=["x"])
    assert r.data == {} and r.source == ""
