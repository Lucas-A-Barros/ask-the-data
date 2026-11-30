import json
import uuid
from datetime import date
from decimal import Decimal

import pytest

from askdata.sources.postgres import PostgresSource
from askdata.sql_guard import GuardError

ALLOW = {"roles": ["*"], "candidates": ["id", "first_name", "last_name"]}


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        self.conn.executed.append(sql)
        if self.conn.fail_with and not sql.upper().startswith("SET"):
            raise self.conn.fail_with

    def fetchall(self):
        return self.conn.rows


class FakeConnection:
    """Stands in for a database connection and records what was sent to it."""

    def __init__(self, rows=None, fail_with=None):
        self.rows = rows or []
        self.fail_with = fail_with
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self, **kwargs):
        return FakeCursor(self)


def make_source(tmp_path, conn):
    return PostgresSource("platform", "dsn", ALLOW, tmp_path / "queries.jsonl", connect=lambda dsn: conn)


def test_refused_sql_never_reaches_the_database(tmp_path):
    def must_not_connect(dsn):
        raise AssertionError("connected for a refused query")

    source = PostgresSource("platform", "dsn", ALLOW, tmp_path / "q.jsonl", connect=must_not_connect)
    with pytest.raises(GuardError):
        source.query("update roles set status = 'x'")


def test_query_runs_read_only_with_a_timeout_and_a_limit(tmp_path):
    conn = FakeConnection(rows=[{"n": 3}])
    rows = make_source(tmp_path, conn).query("select count(*) as n from roles")
    assert rows == [{"n": 3}]
    assert conn.executed[0] == "SET TRANSACTION READ ONLY"
    assert conn.executed[1] == "SET LOCAL statement_timeout = 15000"
    assert conn.executed[2].upper().endswith("LIMIT 200")


def test_every_query_is_logged(tmp_path):
    conn = FakeConnection(rows=[{"n": 3}])
    make_source(tmp_path, conn).query("select count(*) as n from roles")
    entry = json.loads((tmp_path / "queries.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert entry["source"] == "platform" and entry["rows"] == 1 and entry["error"] is None
    assert "roles" in entry["sql"] and "ms" in entry and "time" in entry


def test_refused_and_failed_queries_are_logged_too(tmp_path):
    source = make_source(tmp_path, FakeConnection(fail_with=RuntimeError("statement timeout")))
    with pytest.raises(GuardError):
        source.query("delete from roles")
    with pytest.raises(RuntimeError):
        source.query("select id from roles")
    entries = [json.loads(line) for line in (tmp_path / "queries.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "SELECT" in entries[0]["error"]
    assert "statement timeout" in entries[1]["error"]


def test_trusted_query_skips_the_allowlist_but_stays_read_only(tmp_path):
    conn = FakeConnection(rows=[])
    make_source(tmp_path, conn).query_trusted("select id, total from invoices")
    assert conn.executed == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout = 60000",
        "select id, total from invoices",
    ]


def test_database_types_are_made_plain(tmp_path):
    key = uuid.uuid4()
    conn = FakeConnection(rows=[{"id": key, "fee": Decimal("12.50"), "day": date(2026, 10, 1)}])
    rows = make_source(tmp_path, conn).query("select id from roles")
    assert rows == [{"id": str(key), "fee": 12.5, "day": date(2026, 10, 1)}]


def test_describe_lists_allowed_tables_and_columns(tmp_path):
    assert make_source(tmp_path, FakeConnection()).describe() == ALLOW
