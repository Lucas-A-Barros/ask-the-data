"""Wires the pieces together: settings in, a ready Toolbox out.

The front ends (Slack, MCP) call build_toolbox once at start-up. It loads the
profile and the metric catalog and starts a background thread that fills the
engine (spreadsheet tabs, then the database extracts) and then reloads
everything every refresh_minutes. The first load takes about a minute, and an
MCP client gives up on a server that is slow to start, so build_toolbox returns
before it finishes; until then the data tools answer that the data is still
loading. A failed reload keeps the previous data; the problem shows up as a
caveat on the answers it affects.
"""

import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic

from askdata.agent import answer_question
from askdata.answer import AgentAnswer, build_system_prompt
from askdata.config import Profile, Settings, load_profile
from askdata.semantic.catalog import Metric, catalog_text, load_catalog
from askdata.sources.postgres import PostgresSource, load_extracts
from askdata.load_report import LoadReport
from askdata.sources.sheet import refresh
from askdata.sources.snowflake import SnowflakeEngine, search_roles_tool
from askdata.store import DuckDBEngine
from askdata.tools import Toolbox

CATALOG_PATH = Path(__file__).parent / "semantic" / "metrics.yaml"
QUERY_LOG = Path("logs") / "queries.jsonl"


class DataLoader:
    """Loads the engine and remembers the latest report on how that went."""

    def __init__(self, engine: DuckDBEngine, profile: Profile, settings: Settings,
                 catalog: dict[str, Metric], sources: dict[str, PostgresSource]) -> None:
        self.engine = engine
        self.profile = profile
        self.settings = settings
        self.catalog = catalog
        self.sources = sources
        self._report = LoadReport(loaded_at=engine.loaded_at(), loading=True)

    def load(self) -> LoadReport:
        try:
            report = refresh(self.engine, self.profile, self.settings, self.catalog)
            extract_dir = self.settings.profile_dir / "extracts"
            if extract_dir.exists():
                load_extracts(self.engine, self.sources, extract_dir, self.profile.timezone, report)
                if not report.error:  # after a failed sheet refresh the main tables keep their old load time
                    report.loaded_at = self.engine.loaded_at()
        except Exception as error:  # keep serving the previous data, and say why it is old
            report = LoadReport(loaded_at=self.engine.loaded_at(), error=f"{type(error).__name__}: {error}")
        self._report = report
        return report

    def current(self) -> LoadReport:
        return self._report

    def keep_fresh(self) -> None:
        """Load now, then reload every refresh_minutes, forever. Runs in a background thread."""
        while True:
            self.load()
            time.sleep(self.profile.refresh_minutes * 60)


def _sources(settings: Settings, profile: Profile) -> dict[str, PostgresSource]:
    """A source for each database that has a connection string in .env."""
    sources = {}
    for name, dsn in (("platform", settings.platform_dsn), ("signals", settings.signals_dsn)):
        if dsn:
            sources[name] = PostgresSource(name, dsn, profile.sql_allowlist.get(name, {}), QUERY_LOG)
    return sources


def build_toolbox(settings: Settings, start_refresh_thread: bool = True) -> Toolbox:
    profile = load_profile(settings.profile_dir)
    catalog = load_catalog(CATALOG_PATH)
    zone = ZoneInfo(profile.timezone)
    if profile.sheet_id is None:
        return _snowflake_toolbox(settings, profile, catalog, zone)

    engine = DuckDBEngine()
    sources = _sources(settings, profile)
    loader = DataLoader(engine, profile, settings, catalog, sources)
    if start_refresh_thread:
        threading.Thread(target=loader.keep_fresh, daemon=True, name="data-refresh").start()
    else:  # tests and evals want the data in place before the first question
        loader.load()

    return Toolbox(profile, catalog, engine, sources,
                   load_report=loader.current,
                   today=lambda: datetime.now(zone).date())


def _snowflake_toolbox(settings: Settings, profile: Profile, catalog: dict[str, Metric], zone: ZoneInfo) -> Toolbox:
    """A profile with no spreadsheet reads tables a loader already put in Snowflake; nothing to refresh here."""
    if not settings.snowflake:
        raise ValueError(f"The '{profile.name}' profile reads Snowflake: set the SNOWFLAKE_ values in .env.")
    engine = SnowflakeEngine(settings.snowflake)
    return Toolbox(profile, catalog, engine, {},
                   load_report=lambda: LoadReport(loaded_at=engine.loaded_at()),
                   today=lambda: datetime.now(zone).date(),
                   extra={"search_roles": search_roles_tool(engine)})


class Assistant:
    """The toolbox plus the model: what a front end needs to answer a question."""

    def __init__(self, toolbox: Toolbox, client, model: str) -> None:
        self.toolbox = toolbox
        self.client = client
        self.model = model

    def ask(self, question: str, history: list[dict] | None = None, user: str = "") -> AgentAnswer:
        # Rebuilt per question so "today" is always right; it only changes once a day,
        # so the prompt cache still holds within a day.
        system = build_system_prompt(self.toolbox.profile, catalog_text(self.toolbox.catalog), self.toolbox.today())
        return answer_question(question, history or [], self.toolbox, self.client, self.model, user, system)


def build_assistant(settings: Settings, start_refresh_thread: bool = True) -> Assistant:
    toolbox = build_toolbox(settings, start_refresh_thread)
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return Assistant(toolbox, client, settings.model)
