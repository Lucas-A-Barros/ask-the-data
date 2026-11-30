"""Runs against the Snowflake demo account, after profiles/demo/load_snowflake.py has loaded it.

Run with:  python -m uv run pytest -m snowflake -v
"""

from datetime import date
from pathlib import Path

import pytest

from askdata.config import load_profile, load_settings
from askdata.load_report import LoadReport
from askdata.semantic.catalog import load_catalog, render_sql
from askdata.sources.snowflake import SnowflakeEngine, search_roles_tool
from askdata.tools import Toolbox
from evals.golden import load_cases, pick_number, within

pytestmark = pytest.mark.snowflake

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
DEMO = Path("profiles/demo")


@pytest.fixture(scope="module")
def engine():
    settings = load_settings()
    if not settings.snowflake:
        pytest.skip("the SNOWFLAKE_ settings are not in .env")
    return SnowflakeEngine(settings.snowflake)


@pytest.mark.parametrize("name", sorted(CATALOG))
def test_every_metric_runs_on_snowflake(name, engine):
    metric = CATALOG[name]
    args = {"start": date(2026, 10, 1), "end": date(2026, 10, 31), "months": 6}
    assert engine.query(render_sql(metric, {p.name: args[p.name] for p in metric.params}, engine.dialect)), name


@pytest.mark.parametrize("case", load_cases(DEMO / "evals" / "golden.yaml"), ids=lambda case: case["id"])
def test_demo_golden_case_through_the_toolbox(case, engine):
    box = Toolbox(load_profile(DEMO), CATALOG, engine, {},
                  load_report=lambda: LoadReport(loaded_at=engine.loaded_at()), today=lambda: date(2026, 11, 29))
    result = box.get_metric(case["metric"], case["args"])
    assert result.ok, result.caveats
    actual = pick_number(result.data["rows"], case["pick"])
    assert within(actual, case["expected"], case["tolerance_pct"]), (case["id"], actual)


def test_free_sql_sees_the_demo_tables_by_their_lower_case_names(engine):
    box = Toolbox(load_profile(DEMO), CATALOG, engine, {},
                  load_report=lambda: LoadReport(loaded_at=engine.loaded_at()), today=lambda: date(2026, 11, 29))
    tables = box.describe_schema("data").data["tables"]
    assert "roles" in tables and "client" in tables["roles"]
    assert not any(name.startswith("information_schema") or name in ("columns", "tables") for name in tables)
    result = box.run_readonly_sql("data", "select client, count(*) as n from roles group by client order by n desc")
    assert result.ok, result.caveats
    assert result.data["rows"][0]["n"] >= 20


def test_search_roles_finds_data_roles_best_match_first(engine):
    result = search_roles_tool(engine).run({"query": "data engineer pipelines"})
    assert result.ok and result.data["rows"]
    top = result.data["rows"][0]
    assert top["role_title"] == "Data Engineer" and top["matched_words"] == 3


def test_the_agent_session_uses_no_secondary_roles(engine):
    # A secondary role (say the loader) would authorize deletes the read-only role cannot do.
    roles = engine.query("select current_secondary_roles() as roles")[0]["roles"]
    assert '"roles":""' in roles.replace(" ", ""), roles
    with pytest.raises(Exception, match="(?i)insufficient privileges|not authorized|does not exist"):
        engine.query("delete from _load_log")


def test_the_reader_role_cannot_write(engine):
    with pytest.raises(Exception, match="(?i)insufficient privileges|not authorized"):
        engine.query("create table should_not_exist (x int)")
