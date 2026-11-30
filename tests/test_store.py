from datetime import date, datetime, timezone

import duckdb
import pytest

from askdata.store import DuckDBEngine


def test_load_then_query_returns_dict_rows():
    engine = DuckDBEngine()
    engine.load_table("t", ["id", "amount", "day"], [("a", 1.5, date(2026, 10, 1)), ("b", 2.5, date(2026, 10, 2))])
    rows = engine.query("select id, amount from t where day > cast('2026-10-01' as date)")
    assert rows == [{"id": "b", "amount": 2.5}]


def test_none_values_become_null():
    engine = DuckDBEngine()
    engine.load_table("t", ["id", "amount"], [("a", None), ("b", 4.0)])
    assert engine.query("select sum(amount) as total, count(*) as n from t") == [{"total": 4.0, "n": 2}]


def test_whole_and_decimal_numbers_in_one_column_are_summable():
    engine = DuckDBEngine()
    engine.load_table("t", ["amount"], [(1,), (2.5,)])
    assert engine.query("select sum(amount) as total from t") == [{"total": 3.5}]


def test_mixed_text_and_number_column_is_kept_as_text():
    engine = DuckDBEngine()
    engine.load_table("t", ["code"], [(7,), ("seven",)])
    assert engine.query("select code from t order by code") == [{"code": "7"}, {"code": "seven"}]


def test_loading_again_replaces_the_table():
    engine = DuckDBEngine()
    engine.load_table("t", ["id"], [("a",), ("b",)])
    engine.load_table("t", ["id"], [("c",)])
    assert engine.query("select id from t") == [{"id": "c"}]


def test_empty_table_can_be_loaded_and_queried():
    engine = DuckDBEngine()
    engine.load_table("t", ["id", "amount"], [])
    assert engine.query("select count(*) as n from t") == [{"n": 0}]


def test_loaded_at_is_set_by_a_load():
    engine = DuckDBEngine()
    before = datetime.now(timezone.utc)
    engine.load_table("t", ["id"], [("a",)])
    assert engine.loaded_at() >= before
    assert engine.dialect == "duckdb"


@pytest.mark.parametrize("sql", ["select * from read_text('pyproject.toml')", "select * from glob('*')",
                                 "set enable_external_access = true"])
def test_queries_cannot_reach_files_or_reopen_access(sql):
    # Free SQL runs here: it must not read .env or any other file on the machine.
    with pytest.raises(duckdb.Error):
        DuckDBEngine().query(sql)


def test_a_runaway_query_is_stopped():
    engine = DuckDBEngine(timeout_seconds=0.5)
    with pytest.raises(duckdb.Error):
        engine.query("select count(*) from range(100000000) a, range(100000000) b")
    assert engine.query("select 1 as one") == [{"one": 1}]  # the engine still works afterwards
