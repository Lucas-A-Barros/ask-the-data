from datetime import date
from pathlib import Path

import pytest
import sqlglot

from askdata.semantic.catalog import Metric, Param, catalog_text, headline, load_catalog, render_sql
from fixtures import tiny_engine

CATALOG_PATH = Path("engine/askdata/semantic/metrics.yaml")
OCTOBER = {"start": date(2026, 10, 1), "end": date(2026, 10, 31)}

COUNT_ROLES = Metric(
    name="x",
    description="d",
    source="Master Dash",
    sql="select count(*) as value from roles where request_date between :start and :end",
    params=(Param("start", "date", (), True), Param("end", "date", (), True)),
    unit="count",
    kind="scalar",
    freshness="event",
    history_sql=None,
    caveat=None,
)


def run(metric_name: str, args: dict) -> list[dict]:
    catalog = load_catalog(CATALOG_PATH)
    return tiny_engine().query(render_sql(catalog[metric_name], args, "duckdb"))


def test_render_sql_binds_typed_literals():
    sql = render_sql(COUNT_ROLES, OCTOBER, "duckdb")
    assert "CAST('2026-10-01' AS DATE)" in sql
    assert ":start" not in sql


def test_render_sql_rejects_a_missing_param():
    with pytest.raises(ValueError, match="start"):
        render_sql(COUNT_ROLES, {"end": date(2026, 10, 31)}, "duckdb")


def test_render_sql_rejects_text_where_a_date_is_expected():
    args = {"start": "2026-10-01'; drop table roles; --", "end": date(2026, 10, 31)}
    with pytest.raises(ValueError, match="date"):
        render_sql(COUNT_ROLES, args, "duckdb")


def test_render_sql_rejects_an_enum_value_outside_its_choices():
    metric = Metric(
        name="by_service", description="d", source="s",
        sql="select count(*) as value from roles where service_type = :service",
        params=(Param("service", "enum", ("contingency", "staffing"), True),),
        unit="count", kind="scalar", freshness="event", history_sql=None, caveat=None,
    )
    assert "'staffing'" in render_sql(metric, {"service": "staffing"}, "duckdb")
    with pytest.raises(ValueError, match="service"):
        render_sql(metric, {"service": "x' or '1'='1"}, "duckdb")


def test_every_shipped_metric_translates_to_snowflake():
    catalog = load_catalog(CATALOG_PATH)
    samples = {"start": OCTOBER["start"], "end": OCTOBER["end"], "months": 6}
    for metric in catalog.values():
        args = {p.name: samples[p.name] for p in metric.params}  # each metric gets only its own params
        sql = render_sql(metric, args, "snowflake")
        sqlglot.parse_one(sql, read="snowflake")  # raises if the output is not valid Snowflake SQL


def test_revenue_splits_by_service_and_totals():
    rows = run("revenue", OCTOBER)
    assert {r["service"]: r["value"] for r in rows} == {
        "contingency": 1000, "staffing": 200, "rpo": 50, "total": 1250}
    assert rows[-1]["service"] == "total"


def test_staffing_counts_in_its_service_month_not_its_billing_month():
    # The reporting sheet's revenue grid anchors staffing on the month/year columns.
    rows = run("revenue", {"start": date(2026, 9, 1), "end": date(2026, 9, 30)})
    assert {r["service"]: r["value"] for r in rows}["staffing"] == 100


def test_revenue_as_of_a_date_inside_the_month():
    # As of Oct 10: only the 200 retainer has closed; staffing and RPO months count in full.
    rows = run("revenue", {"start": date(2026, 10, 1), "end": date(2026, 10, 10)})
    assert {r["service"]: r["value"] for r in rows} == {
        "contingency": 200, "staffing": 200, "rpo": 50, "total": 450}


def test_revenue_for_a_window_with_no_rows_is_zero_not_null():
    rows = run("revenue", {"start": date(2030, 1, 1), "end": date(2030, 1, 31)})
    assert {r["service"]: r["value"] for r in rows} == {
        "contingency": 0, "staffing": 0, "rpo": 0, "total": 0}


def test_a_client_whose_first_role_is_marked_reactivated_is_not_new():
    # The sheet's history starts in 2025; an older client's first role there is marked "Reactivated".
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    ember = ("R8", "Ember", "Analyst", "contingency", date(2026, 10, 8), "Open", 3000.0, False, "Reactivated ")
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [ember])
    catalog = load_catalog(CATALOG_PATH)
    rows = engine.query(render_sql(catalog["new_clients"], OCTOBER, "duckdb"))
    assert [r["client"] for r in rows] == ["Acme"]


def test_reactivations_are_roles_marked_reactivated_without_guarantees():
    # October: Borealis's Bookkeeper is marked Reactivated; its guarantee replacement is not counted.
    rows = run("reactivations", OCTOBER)
    assert [(r["client"], r["role_title"], r["fee_usd"]) for r in rows] == [("Borealis", "Bookkeeper", 5000.0)]


def test_reactivations_split_roles_back_from_on_hold_from_new_roles():
    # The sheet marks a role reopened from On Hold "Reactivated - On Hold" (Juli, 2026-11-27).
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    reopened = ("R11", "Borealis", "Auditor", "contingency", date(2026, 10, 20), "Open", 4000.0, False,
                "Reactivated - On Hold")
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [reopened])
    catalog = load_catalog(CATALOG_PATH)
    rows = engine.query(render_sql(catalog["reactivations"], OCTOBER, "duckdb"))
    assert [(r["role_title"], r["category"]) for r in rows] == [
        ("Bookkeeper", "new_role_existing_client"), ("Auditor", "reactivated_from_on_hold")]


def test_a_client_whose_first_role_came_back_from_on_hold_is_not_new():
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    ember = ("R12", "Ember", "Analyst", "contingency", date(2026, 10, 8), "Open", 3000.0, False, "Reactivated - On Hold")
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [ember])
    catalog = load_catalog(CATALOG_PATH)
    assert [r["client"] for r in engine.query(render_sql(catalog["new_clients"], OCTOBER, "duckdb"))] == ["Acme"]


def test_reactivations_read_the_flag_loosely():
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    extra = ("R9", "Borealis", "Auditor", "contingency", date(2026, 10, 15), "Open", 4000.0, False, " reactivated ")
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [extra])
    catalog = load_catalog(CATALOG_PATH)
    rows = engine.query(render_sql(catalog["reactivations"], OCTOBER, "duckdb"))
    assert len(rows) == 2


def test_new_clients_counts_first_ever_engagement_once():
    rows = run("new_clients", OCTOBER)
    assert [r["client"] for r in rows] == ["Acme"]
    assert rows[0]["roles_opened"] == 3


def test_guarantees_are_excluded_from_new_roles():
    assert run("new_roles", OCTOBER) == [{"value": 4}]


def test_report_revenue_adds_up_the_tracker_like_the_weekly_report():
    from fixtures import TRACKER, TRACKER_COLUMNS
    engine = tiny_engine()
    extra = [
        (date(2026, 10, 1), "Staffing - Current", "Cobalt", "Contractor", "Contractor One", 500.0, "ana", date(2025, 1, 6)),
        (date(2026, 10, 1), "Retainer", "Acme", "Designer", "", 100.0, "bruno", date(2026, 10, 10)),
        (date(2026, 10, 1), "Signed Contract", "Borealis", "Controller", "Candidate F", 300.0, "ana", date(2026, 10, 15)),
        (date(2026, 10, 1), "Accepted Offer", "Acme", "Analyst", "Candidate G", 999.0, "bruno", date(2026, 10, 12)),
        (date(2026, 10, 1), "Signed Contract", "Acme", "Analyst", "Candidate H", 50.0, "bruno", date(2026, 10, 30)),
    ]
    engine.load_table("month_tracker", TRACKER_COLUMNS, TRACKER + extra)
    catalog = load_catalog(CATALOG_PATH)

    def total(end):
        rows = engine.query(render_sql(catalog["report_revenue"], {"start": date(2026, 10, 1), "end": end}, "duckdb"))
        return headline(catalog["report_revenue"], rows)

    # Already Started 800 (Oct 22) + Staffing 500 + Retainer 100 + Signed Contract 300; not the accepted offer,
    # the pending or final-stage rows, or the contract closing after the as-of date.
    assert total(date(2026, 10, 23)) == 1700
    assert total(date(2026, 10, 14)) == 600


def test_internal_hiring_is_not_a_new_client_or_a_new_role():
    # The weekly report lists the company's own hiring apart from client roles.
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    ours = ("R10", "Our Team", "Web Developer", "contingency", date(2026, 10, 9), "Open", 0.0, False, None)
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [ours])
    engine.load_table("internal_clients", ["client"], [("Our Team",)])
    catalog = load_catalog(CATALOG_PATH)
    assert [r["client"] for r in engine.query(render_sql(catalog["new_clients"], OCTOBER, "duckdb"))] == ["Acme"]
    assert engine.query(render_sql(catalog["new_roles"], OCTOBER, "duckdb")) == [{"value": 4}]


def test_retainer_is_revenue_but_not_a_placement():
    assert run("placements_count", OCTOBER) == [{"value": 1}]


def test_revenue_history_gives_monthly_totals_before_the_window():
    catalog = load_catalog(CATALOG_PATH)
    metric = catalog["revenue"]
    history = Metric(**{**metric.__dict__, "sql": metric.history_sql})
    rows = tiny_engine().query(render_sql(history, OCTOBER, "duckdb"))
    assert [r["value"] for r in rows] == [640]  # September: 500 + 100 + 40; April 2025 is outside 12 months


def test_load_catalog_names_the_broken_metric(tmp_path):
    path = tmp_path / "metrics.yaml"
    path.write_text(
        "metrics:\n"
        "  bad_metric:\n"
        "    description: d\n    source: s\n    unit: count\n    kind: scalar\n    freshness: event\n"
        "    params: {}\n"
        "    sql: select from where (\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="bad_metric"):
        load_catalog(path)


def test_load_catalog_rejects_a_placeholder_with_no_param(tmp_path):
    path = tmp_path / "metrics.yaml"
    path.write_text(
        "metrics:\n"
        "  loose:\n"
        "    description: d\n    source: s\n    unit: count\n    kind: scalar\n    freshness: event\n"
        "    params: {}\n"
        "    sql: select count(*) as value from roles where request_date > :start\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="loose.*start"):
        load_catalog(path)


def test_catalog_text_lists_names_descriptions_and_params():
    text = catalog_text(load_catalog(CATALOG_PATH))
    assert "revenue" in text and "new_clients" in text
    assert "start (date)" in text and "end (date)" in text


# --- parameters, headline values and what a metric reads (owned by the catalog) -----------

def test_metric_args_turn_text_into_typed_values_and_ignore_other_keys():
    from askdata.semantic.catalog import metric_args
    catalog = load_catalog(CATALOG_PATH)
    args = metric_args(catalog["revenue"], {"name": "revenue", "start": "2026-10-01", "end": date(2026, 10, 31)})
    assert args == {"start": date(2026, 10, 1), "end": date(2026, 10, 31)}


def test_metric_args_explain_a_missing_or_badly_written_param():
    from askdata.semantic.catalog import metric_args
    catalog = load_catalog(CATALOG_PATH)
    with pytest.raises(ValueError, match="months"):
        metric_args(catalog["clients_without_role_in_months"], {"end": "2026-10-31"})
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        metric_args(catalog["revenue"], {"start": "October", "end": "2026-10-31"})
    with pytest.raises(ValueError, match="whole number"):
        metric_args(catalog["clients_without_role_in_months"], {"end": "2026-10-31", "months": -2})


def test_a_snapshot_metric_takes_no_args():
    from askdata.semantic.catalog import metric_args
    assert metric_args(load_catalog(CATALOG_PATH)["pipeline_value"], {"end": "2026-10-31"}) == {}


def test_the_headline_value_of_scalar_and_row_metrics():
    from askdata.semantic.catalog import headline
    catalog = load_catalog(CATALOG_PATH)
    assert headline(catalog["revenue"], run("revenue", OCTOBER)) == 1250  # the row marked by value_row
    assert headline(catalog["placements_count"], run("placements_count", OCTOBER)) == 1
    assert headline(catalog["new_clients"], run("new_clients", OCTOBER)) is None  # a list has no headline


def test_the_catalog_knows_which_tables_and_columns_a_metric_reads():
    catalog = load_catalog(CATALOG_PATH)
    assert catalog["revenue"].tables == {"placements", "staffing_months", "rpo_months"}
    assert "usd_revenue" in catalog["revenue"].columns and "parts" not in catalog["revenue"].tables
