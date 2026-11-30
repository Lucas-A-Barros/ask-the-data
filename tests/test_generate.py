"""The demo profile's synthetic data: same shapes as the private tables, invented values."""

from datetime import date
from pathlib import Path

import pytest

from askdata.semantic.catalog import load_catalog, render_sql
from askdata.store import DuckDBEngine
from askdata.tables import EXTRACT_COLUMNS, PROFILE_TABLE_COLUMNS, SHEET_TABLE_COLUMNS
from evals.golden import load_cases, pick_number, within
from fixtures import CLIENTS_COLUMNS, PLACEMENTS_COLUMNS, RPO_COLUMNS, ROLES_COLUMNS, STAFFING_COLUMNS
from generate import generate, write_golden

CATALOG = load_catalog(Path("engine/askdata/semantic/metrics.yaml"))
# Built once from the private client list and git-ignored; absent in the public repo.
DENYLIST = Path("tests/private_client_names.txt")


@pytest.fixture(scope="module")
def tables():
    return generate()


@pytest.fixture(scope="module")
def engine(tables):
    eng = DuckDBEngine()
    for name, (columns, rows) in tables.items():
        eng.load_table(name, columns, rows)
    return eng


def test_generation_is_deterministic():
    assert generate(seed=1) == generate(seed=1)
    assert generate(seed=1) != generate(seed=2)


def test_shapes_match_the_private_tables(tables):
    expected = {"roles": ROLES_COLUMNS + ["description"], "placements": PLACEMENTS_COLUMNS,
                "staffing_months": STAFFING_COLUMNS, "rpo_months": RPO_COLUMNS, "clients": CLIENTS_COLUMNS,
                **SHEET_TABLE_COLUMNS, **EXTRACT_COLUMNS, **PROFILE_TABLE_COLUMNS}
    assert {name: columns for name, (columns, _) in tables.items()} == expected
    for name, (columns, rows) in tables.items():
        assert rows or name in PROFILE_TABLE_COLUMNS, name  # profile tables may be empty
        assert all(len(row) == len(columns) for row in rows), name


def test_referential_integrity(tables):
    clients = {row[0] for row in tables["clients"][1]}
    roles = {row[0]: row for row in tables["roles"][1]}
    assert {row[1] for row in roles.values()} <= clients
    for placement in tables["placements"][1]:
        role = roles[placement[1]]
        assert placement[2] == role[1]  # same client
        assert placement[3] >= role[4]  # closed after the request
    assert {row[0] for row in tables["role_pipeline"][1]} <= set(roles)
    assert {row[1] for row in tables["stage_events"][1]} <= set(roles)


def test_the_data_looks_like_a_recruiting_business(tables):
    roles = tables["roles"][1]
    per_client = {}
    for role in roles:
        per_client[role[1]] = per_client.get(role[1], 0) + 1
    assert 100 <= len(tables["clients"][1]) <= 140
    assert max(per_client.values()) >= 20
    assert sorted(per_client.values())[len(per_client) // 2] <= 3  # most clients open few roles
    placed = {p[1] for p in tables["placements"][1] if p[6]}
    regular = [r for r in roles if not r[7]]
    assert 0.12 <= len(placed) / len(regular) <= 0.25
    assert 0.02 <= sum(1 for r in roles if r[7]) / len(roles) <= 0.08
    assert len({row[2] for row in tables["staffing_months"][1]}) == 15
    assert len({row[1] for row in tables["rpo_months"][1]}) == 3
    assert min(row[2] for row in tables["client_touches"][1]).date() > date(2026, 9, 30)


@pytest.mark.parametrize("name", sorted(CATALOG))
def test_every_shared_metric_runs_on_generated_data(name, engine):
    metric = CATALOG[name]
    args = {"start": date(2026, 10, 1), "end": date(2026, 10, 31), "months": 6}
    rows = engine.query(render_sql(metric, {p.name: args[p.name] for p in metric.params}, engine.dialect))
    assert rows, name


def test_golden_cases_computed_in_python_match_the_metric_sql(tables, engine, tmp_path):
    path = tmp_path / "golden.yaml"
    write_golden(tables, path, today=date(2026, 11, 29))
    cases = load_cases(path)
    assert len(cases) == 4 * 5  # four Fridays, five figures each
    for case in cases:
        metric = CATALOG[case["metric"]]
        rows = engine.query(render_sql(metric, case["args"], engine.dialect))
        actual = pick_number(rows, case["pick"])
        assert within(actual, case["expected"], case["tolerance_pct"]), (case["id"], actual)


def test_no_real_client_names_in_the_output(tables):
    if not DENYLIST.exists():
        pytest.skip("no private client list on this machine")
    real = {line.strip().lower() for line in DENYLIST.read_text(encoding="utf-8").splitlines() if line.strip()}
    generated = {name.lower() for table in tables.values() for row in table[1] for name in row
                 if isinstance(name, str)}
    assert not real & generated
