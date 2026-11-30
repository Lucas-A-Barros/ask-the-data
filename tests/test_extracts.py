from datetime import date, datetime, timezone

from askdata.load_report import LoadReport
from askdata.sources.postgres import load_extracts
from askdata.store import DuckDBEngine
from askdata.tables import EXTRACT_COLUMNS

PIPELINE_ROW = {"role_id": "r1", "client": "Acme", "role_title": "Analyst", "service_type": "contingency",
                "status_group": "Active", "recruiting_status": "active", "requested_date": date(2026, 10, 5),
                "fee_potential_usd": 9000.0, "final_stage_candidates": 1, "vacancies_open": 1}
EVENT_ROW = {"journey_id": "j1", "role_id": "r1", "client": "Acme",
             "occurred_at": datetime(2026, 11, 14, 1, 30, tzinfo=timezone.utc),  # Nov 13, 22:30 in Sao Paulo
             "event_type": "offer_sent", "stage_name": "Offer", "is_final_stage": True}
TOUCH_ROW = {"touch_id": "t1", "client": "Acme", "logged_at": datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc),
             "response_type": "opened_role", "responded_on": date(2026, 11, 3), "roles_opened": 2}


class FakeSource:
    def __init__(self, name, rows_by_table, failing=False):
        self.name = name
        self.rows_by_table = rows_by_table
        self.failing = failing
        self.queries = []

    def query_trusted(self, sql):
        self.queries.append(sql)
        if self.failing:
            raise RuntimeError("connection refused")
        for table, rows in self.rows_by_table.items():
            if f"-- table: {table}" in sql:
                return rows
        raise AssertionError("unexpected SQL")


def _write_extracts(folder, tables):
    for table, source in tables.items():
        (folder / f"{table}.sql").write_text(f"-- source: {source}\n-- table: {table}\nselect 1\n", encoding="utf-8")


def _setup(tmp_path, signals_failing=False):
    _write_extracts(tmp_path, {"role_pipeline": "platform", "stage_events": "platform", "client_touches": "signals"})
    platform = FakeSource("platform", {"role_pipeline": [PIPELINE_ROW], "stage_events": [EVENT_ROW]})
    signals = FakeSource("signals", {"client_touches": [TOUCH_ROW]}, failing=signals_failing)
    return {"platform": platform, "signals": signals}


def _columns(engine, table):
    return [row["column_name"] for row in engine.query(
        f"select column_name from information_schema.columns where table_name = '{table}' order by ordinal_position")]


def test_each_extract_becomes_a_table_with_exactly_its_columns(tmp_path):
    engine = DuckDBEngine()
    report = LoadReport(datetime.now(timezone.utc))
    load_extracts(engine, _setup(tmp_path), tmp_path, "America/Sao_Paulo", report)
    assert report.table_errors == {}
    assert report.rows == {"client_touches": 1, "role_pipeline": 1, "stage_events": 1}
    for table, columns in EXTRACT_COLUMNS.items():
        assert _columns(engine, table) == columns


def test_the_source_line_picks_the_database(tmp_path):
    sources = _setup(tmp_path)
    load_extracts(DuckDBEngine(), sources, tmp_path, "America/Sao_Paulo", LoadReport(datetime.now(timezone.utc)))
    assert len(sources["platform"].queries) == 2
    assert len(sources["signals"].queries) == 1


def test_timestamps_become_local_time(tmp_path):
    engine = DuckDBEngine()
    load_extracts(engine, _setup(tmp_path), tmp_path, "America/Sao_Paulo", LoadReport(datetime.now(timezone.utc)))
    occurred = engine.query("select occurred_at from stage_events")[0]["occurred_at"]
    assert occurred == datetime(2026, 11, 13, 22, 30)


def test_one_database_down_does_not_stop_the_others(tmp_path):
    engine = DuckDBEngine()
    report = LoadReport(datetime.now(timezone.utc))
    load_extracts(engine, _setup(tmp_path, signals_failing=True), tmp_path, "America/Sao_Paulo", report)
    assert "connection refused" in report.table_errors["client_touches"]
    assert report.rows == {"role_pipeline": 1, "stage_events": 1}


def test_a_failed_extract_keeps_the_previous_table(tmp_path):
    engine = DuckDBEngine()
    load_extracts(engine, _setup(tmp_path), tmp_path, "America/Sao_Paulo", LoadReport(datetime.now(timezone.utc)))
    load_extracts(engine, _setup(tmp_path, signals_failing=True), tmp_path, "America/Sao_Paulo", LoadReport(datetime.now(timezone.utc)))
    assert engine.query("select count(*) as n from client_touches")[0]["n"] == 1


def test_a_missing_column_is_an_error_not_a_table(tmp_path):
    sources = _setup(tmp_path)
    broken = dict(PIPELINE_ROW)
    del broken["vacancies_open"]
    sources["platform"].rows_by_table["role_pipeline"] = [broken]
    report = LoadReport(datetime.now(timezone.utc))
    load_extracts(DuckDBEngine(), sources, tmp_path, "America/Sao_Paulo", report)
    assert "vacancies_open" in report.table_errors["role_pipeline"]


def test_a_source_that_is_not_configured_is_an_error(tmp_path):
    sources = _setup(tmp_path)
    del sources["signals"]
    report = LoadReport(datetime.now(timezone.utc))
    load_extracts(DuckDBEngine(), sources, tmp_path, "America/Sao_Paulo", report)
    assert "signals" in report.table_errors["client_touches"]


def test_an_empty_result_still_creates_the_table(tmp_path):
    sources = _setup(tmp_path)
    sources["signals"].rows_by_table["client_touches"] = []
    engine = DuckDBEngine()
    report = LoadReport(datetime.now(timezone.utc))
    load_extracts(engine, sources, tmp_path, "America/Sao_Paulo", report)
    assert report.rows["client_touches"] == 0
    assert _columns(engine, "client_touches") == EXTRACT_COLUMNS["client_touches"]


def test_plain_dates_are_not_shifted(tmp_path):
    engine = DuckDBEngine()
    load_extracts(engine, _setup(tmp_path), tmp_path, "America/Sao_Paulo", LoadReport(datetime.now(timezone.utc)))
    assert engine.query("select responded_on from client_touches")[0]["responded_on"] == date(2026, 11, 3)
