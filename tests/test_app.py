import threading
import time
from datetime import datetime, timezone

from askdata import app
from askdata.config import load_profile, load_settings
from askdata.semantic.catalog import load_catalog
from askdata.store import DuckDBEngine
from askdata.load_report import LoadReport

PROFILE_YAML = """
name: t
sheet_id: sheet-1
refresh_minutes: 30
timezone: UTC
targets: {quarter_revenue_usd: 100}
sql_allowlist:
  platform: {positions: ["*"]}
"""


def _settings(tmp_path, **env):
    profile_dir = tmp_path / "profiles" / "t"
    (profile_dir / "extracts").mkdir(parents=True)
    (profile_dir / "profile.yaml").write_text(PROFILE_YAML, encoding="utf-8")
    settings = load_settings({"ANTHROPIC_API_KEY": "k", "ASKDATA_PROFILE": "t", **env})
    return settings.__class__(**{**settings.__dict__, "profile_dir": profile_dir})


def _fake_loaders(monkeypatch, sheet_error=None):
    calls = []

    def fake_refresh(engine, profile, settings, catalog):
        calls.append("sheet")
        return LoadReport(datetime(2026, 11, 27, tzinfo=timezone.utc), error=sheet_error)

    def fake_extracts(engine, sources, extract_dir, timezone_name, report):
        calls.append(("extracts", sorted(sources)))
        engine.load_table("role_pipeline", ["role_id"], [("R1",)])  # moves the engine's load time to now
        report.rows["role_pipeline"] = 3
        report.table_errors["client_touches"] = "signals is not configured"

    monkeypatch.setattr(app, "refresh", fake_refresh)
    monkeypatch.setattr(app, "load_extracts", fake_extracts)
    return calls


def test_build_toolbox_loads_the_sheet_then_the_extracts(tmp_path, monkeypatch):
    calls = _fake_loaders(monkeypatch)
    box = app.build_toolbox(_settings(tmp_path, PLATFORM_DSN="postgresql://x"), start_refresh_thread=False)
    assert calls == ["sheet", ("extracts", ["platform"])]
    assert box.load_report().table_errors == {"client_touches": "signals is not configured"}


def test_with_the_refresh_thread_the_toolbox_is_ready_before_the_data(tmp_path, monkeypatch):
    # The MCP client gives up if the server takes too long to start, so the first load runs in the background.
    calls = _fake_loaders(monkeypatch)
    release = threading.Event()
    slow_refresh = app.refresh

    def blocked_refresh(*args):
        release.wait(5)
        return slow_refresh(*args)

    monkeypatch.setattr(app, "refresh", blocked_refresh)
    box = app.build_toolbox(_settings(tmp_path))
    assert box.load_report().loading and calls == []
    release.set()
    for _ in range(100):
        if not box.load_report().loading:
            break
        time.sleep(0.05)
    assert not box.load_report().loading and calls[0] == "sheet"


def test_only_configured_databases_become_sources(tmp_path, monkeypatch):
    _fake_loaders(monkeypatch)
    box = app.build_toolbox(_settings(tmp_path), start_refresh_thread=False)
    assert box.sources == {}


def test_the_assistant_writes_todays_date_into_the_instructions(tmp_path, monkeypatch):
    from test_agent import FakeClient, text
    _fake_loaders(monkeypatch)
    box = app.build_toolbox(_settings(tmp_path), start_refresh_thread=False)
    box.today = lambda: __import__("datetime").date(2026, 11, 30)
    client = FakeClient([text("Hello.")])
    assistant = app.Assistant(box, client, "m")
    answer = assistant.ask("Hi?", user="U1")
    assert answer.text == "Hello."
    assert "2026-11-30" in client.requests[0]["system"]
    assert "revenue" in client.requests[0]["system"]  # the metric catalog is in there too


def test_a_second_load_replaces_the_report(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _fake_loaders(monkeypatch)
    loader = app.DataLoader(DuckDBEngine(), load_profile(settings.profile_dir), settings,
                            load_catalog(app.CATALOG_PATH), {})
    loader.load()
    assert loader.current().error is None
    _fake_loaders(monkeypatch, sheet_error="Sheets API 503")
    loader.load()
    assert loader.current().error == "Sheets API 503"


def test_an_unexpected_failure_while_loading_becomes_the_report(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    _fake_loaders(monkeypatch)
    monkeypatch.setattr(app, "load_extracts", lambda *a: 1 / 0)
    loader = app.DataLoader(DuckDBEngine(), load_profile(settings.profile_dir), settings,
                            load_catalog(app.CATALOG_PATH), {})
    assert "division by zero" in loader.load().error


def test_a_failed_sheet_refresh_keeps_the_old_load_time(tmp_path, monkeypatch):
    # The extracts still load, but the revenue tables are as old as the last good sheet load.
    settings = _settings(tmp_path)
    _fake_loaders(monkeypatch, sheet_error="Sheets API 503")
    loader = app.DataLoader(DuckDBEngine(), load_profile(settings.profile_dir), settings,
                            load_catalog(app.CATALOG_PATH), {})
    assert loader.load().loaded_at == datetime(2026, 11, 27, tzinfo=timezone.utc)
