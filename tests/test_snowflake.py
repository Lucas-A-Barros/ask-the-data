"""The Snowflake pieces that do not need an account: the search tool's shape and the demo wiring."""

from datetime import datetime, timezone

import pytest

from askdata import app
from askdata.config import load_settings
from askdata.sources import snowflake


class FakeSnowflake:
    dialect = "snowflake"
    source_label = "Snowflake tables"

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def query(self, sql, params=None):
        self.calls.append((sql, params))
        return self.rows

    def loaded_at(self):
        return datetime(2026, 11, 27, tzinfo=timezone.utc)


def test_search_roles_returns_short_rows_and_names_the_source():
    engine = FakeSnowflake([{"role_id": "DR0001", "client": "Acme Labs", "role_title": "Data Engineer",
                             "description": "x" * 500, "matched_words": 2}])
    result = snowflake.search_roles_tool(engine).run({"query": "Data pipelines", "limit": 3})
    assert result.ok
    assert result.data["rows"] == [{"role_id": "DR0001", "client": "Acme Labs", "role_title": "Data Engineer",
                                    "snippet": "x" * 300, "matched_words": 2}]
    assert result.source == "Snowflake keyword search (synthetic data)"
    sql, params = engine.calls[0]
    assert "search(" in sql.lower() and "pipelines" not in sql  # the words are bind values, never SQL text
    assert params == ("data", "pipelines", "data pipelines")  # the filter uses the same words as the ranking
    assert "limit 3" in sql


def test_search_roles_keeps_accented_words_and_survives_a_missing_description():
    engine = FakeSnowflake([{"role_id": "R1", "client": "C", "role_title": "T", "description": None,
                             "matched_words": 1}])
    result = snowflake.search_roles_tool(engine).run({"query": "análise de dados"})
    assert result.ok and result.data["rows"][0]["snippet"] == ""
    assert engine.calls[0][1][:3] == ("análise", "de", "dados")


class FakeConnection:
    """Stands in for a Snowflake connection: answers every query with the given rows."""

    def __init__(self, rows):
        self.rows, self.statements = rows, []

    def cursor(self, *args):
        connection = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params=None):
                connection.statements.append(sql)

            def fetchall(self):
                return connection.rows

        return Cursor()


def _engine(monkeypatch, rows):
    connection = FakeConnection(rows)
    monkeypatch.setattr(snowflake.snowflake.connector, "connect", lambda **params: connection)
    return snowflake.SnowflakeEngine({"account": "a"}), connection


def test_the_load_time_is_read_once_then_cached(monkeypatch):
    when = datetime(2026, 11, 27, tzinfo=timezone.utc)
    engine, connection = _engine(monkeypatch, [{"LOADED_AT": when}])
    assert engine.loaded_at() == when and engine.loaded_at() == when
    assert sum("_load_log" in s for s in connection.statements) == 1


def test_an_empty_load_log_says_to_run_the_loader(monkeypatch):
    engine, _ = _engine(monkeypatch, [{"LOADED_AT": None}])
    with pytest.raises(RuntimeError, match="load_snowflake"):
        engine.loaded_at()


def test_the_session_drops_secondary_roles(monkeypatch):
    _, connection = _engine(monkeypatch, [])
    assert "use secondary roles none" in connection.statements


def test_search_roles_keeps_the_limit_and_the_word_count_sensible():
    engine = FakeSnowflake([])
    tool = snowflake.search_roles_tool(engine)
    tool.run({"query": "x", "limit": 500})
    tool.run({"query": "x"})
    tool.run({"query": " ".join(f"w{n}" for n in range(30)) + " w1 W1"})
    assert "limit 20" in engine.calls[0][0] and "limit 5" in engine.calls[1][0]
    assert len(engine.calls[2][1]) == snowflake.MAX_WORDS + 1  # each word once, then the whole question


def test_search_roles_refuses_a_question_without_words():
    engine = FakeSnowflake([])
    result = snowflake.search_roles_tool(engine).run({"query": " ?! "})
    assert not result.ok and engine.calls == []


def test_a_profile_without_a_sheet_runs_on_snowflake_with_the_search_tool(monkeypatch):
    monkeypatch.setattr(app, "SnowflakeEngine", lambda params: FakeSnowflake([]))
    settings = load_settings({"ANTHROPIC_API_KEY": "k", "ASKDATA_PROFILE": "demo", "SNOWFLAKE_ACCOUNT": "a"})
    box = app.build_toolbox(settings, start_refresh_thread=False)
    assert box.engine.dialect == "snowflake"
    assert "search_roles" in box.extra
    assert box.describe_schema("data").source == "Snowflake tables"  # not "spreadsheet tabs"
    assert box.load_report().loaded_at == datetime(2026, 11, 27, tzinfo=timezone.utc)


def test_a_profile_without_a_sheet_needs_snowflake_settings():
    settings = load_settings({"ANTHROPIC_API_KEY": "k", "ASKDATA_PROFILE": "demo"})
    with pytest.raises(ValueError, match="SNOWFLAKE_"):
        app.build_toolbox(settings, start_refresh_thread=False)
