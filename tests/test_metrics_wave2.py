"""The second-wave metrics, on the fixture data (tests/fixtures.py).

October 2026 in the fixture: Direct Hire 1000 (Acme), Staffing 200 (Cobalt), RPO 50.
Open roles: R2 to R6 (47,000 expected payout); R7 is a guarantee.
"""

from datetime import date
from pathlib import Path

from askdata.semantic.catalog import load_catalog, render_sql
from fixtures import PLACEMENTS, PLACEMENTS_COLUMNS, tiny_engine

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
SEP_OCT = {"start": date(2026, 9, 1), "end": date(2026, 10, 31)}
OCTOBER = {"start": date(2026, 10, 1), "end": date(2026, 10, 31)}


def run(name, args, engine=None):
    return (engine or tiny_engine()).query(render_sql(CATALOG[name], args, "duckdb"))


def test_revenue_by_month_gives_one_row_per_month_by_service():
    rows = run("revenue_by_month", SEP_OCT)
    assert [(str(r["month"]), r["contingency"], r["staffing"], r["rpo"], r["total"]) for r in rows] == [
        ("2026-09-01", 500, 100, 40, 640), ("2026-10-01", 1000, 200, 50, 1250)]


def test_revenue_by_channel_leaves_out_rpo_and_sorts_by_revenue():
    rows = run("revenue_by_channel", OCTOBER)
    assert [(r["channel"], r["total"]) for r in rows] == [("Inbound", 1000), ("Outbound", 200)]


def test_revenue_from_a_client_missing_from_the_master_list_is_undefined():
    engine = tiny_engine()
    extra = ("P9", None, "Zeta", date(2026, 10, 9), 300.0, False, True, "Analyst", "ana")
    engine.load_table("placements", PLACEMENTS_COLUMNS, PLACEMENTS + [extra])
    rows = run("revenue_by_channel", OCTOBER, engine)
    assert ("Undefined", 300) in [(r["channel"], r["total"]) for r in rows]


def test_clients_new_vs_returning_adds_up():
    row = run("clients_new_vs_returning", OCTOBER)[0]
    assert (row["active_clients"], row["new_clients"], row["returning_clients"]) == (2, 1, 1)


def test_a_client_whose_only_role_is_a_guarantee_is_not_active():
    # Live: leaving guarantees out matches the reporting sheet's active-client count in all 11 months.
    from fixtures import ROLES, ROLES_COLUMNS
    engine = tiny_engine()
    replacement = ("R8", "Cobalt", "Engineer (replacement)", "staffing", date(2026, 10, 9), "Open", 0.0, True, "New")
    engine.load_table("roles", ROLES_COLUMNS, ROLES + [replacement])
    assert run("clients_new_vs_returning", OCTOBER, engine)[0]["active_clients"] == 2


def test_conversion_rate_counts_roles_with_a_later_placement_of_the_same_title():
    # October: 4 roles opened (the guarantee is left out); Acme's Data Engineer was placed on Oct 22.
    row = run("conversion_rate", OCTOBER)[0]
    assert (row["roles_opened"], row["roles_converted"], row["value"]) == (4, 1, 25.0)


def test_conversion_rate_is_null_when_no_role_opened():
    assert run("conversion_rate", {"start": date(2030, 1, 1), "end": date(2030, 1, 31)})[0]["value"] is None


def test_conversion_rate_settles_slowly():
    assert CATALOG["conversion_rate"].freshness == "maturing"


def test_pipeline_value_is_the_open_roles_with_three_close_rates():
    row = run("pipeline_value", {})[0]
    assert (row["open_roles"], row["open_pipeline_usd"]) == (5, 47000)
    assert (row["conservative_usd"], row["expected_usd"], row["optimistic_usd"]) == (7050, 11750, 16450)


def test_placements_by_talent_partner():
    rows = run("placements_by_talent_partner", OCTOBER)
    assert [(r["talent_partner"], r["placements"], r["revenue_usd"]) for r in rows] == [("bruno", 1, 1000)]


def test_open_roles_by_client():
    rows = run("open_roles_by_client", {})
    assert [(r["client"], r["open_roles"], r["pipeline_usd"]) for r in rows] == [
        ("Acme", 3, 30000), ("Borealis", 2, 17000)]


def test_clients_without_a_role_in_n_months():
    rows = run("clients_without_role_in_months", {"end": date(2027, 6, 30), "months": 6})
    assert [(r["client"], r["lifetime_placements"], r["lifetime_revenue_usd"]) for r in rows] == [
        ("Borealis", 2, 9500), ("Acme", 1, 1000)]
    assert run("clients_without_role_in_months", {"end": date(2027, 6, 30), "months": 9}) == []
