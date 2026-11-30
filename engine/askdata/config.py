"""Settings and profiles.

Two kinds of configuration, kept apart on purpose:

- Settings: secrets and switches, read from environment variables (.env).
  This is the only module that reads the environment.
- Profile: non-secret facts about one deployment (which sheet tabs to load,
  targets, which tables free SQL may touch), read from profiles/<name>/profile.yaml.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

DEFAULT_PROFILE = "demo"
DEFAULT_MODEL = "claude-sonnet-5-5"
SNOWFLAKE_PREFIX = "SNOWFLAKE_"


@dataclass(frozen=True)
class Settings:
    profile: str
    profile_dir: Path
    anthropic_api_key: str
    model: str
    platform_dsn: str | None
    signals_dsn: str | None
    google_credentials_file: str | None
    slack_bot_token: str | None
    slack_app_token: str | None
    slack_channels: tuple[str, ...]  # channel IDs the bot may answer in
    slack_users: tuple[str, ...]  # user IDs whose direct messages it answers
    snowflake: dict[str, str]


@dataclass(frozen=True)
class TabSpec:
    """How one spreadsheet tab becomes one table."""

    table: str
    header_row: int  # 1-based row number of the column names
    id_column: str  # rows where this column is blank are dropped


@dataclass(frozen=True)
class MonthlyTabSpec:
    """A sheet kept as one tab per month (such as a hand-kept month tracker), loaded as one table.

    The tab for a month is named with tab_format (strftime), e.g. "%B %Y" -> "November 2026".
    columns maps each table column to the header text in the tab.
    """

    sheet_id: str
    tab_format: str
    table: str
    header_row: int
    columns: dict[str, str]
    months_back: int = 1  # also load this many earlier months


@dataclass(frozen=True)
class Profile:
    name: str
    sheet_id: str | None
    tabs: dict[str, TabSpec]
    targets: dict[str, float]
    # source name -> table name -> allowed columns (["*"] means every column)
    sql_allowlist: dict[str, dict[str, list[str]]]
    glossary: str
    refresh_minutes: int
    timezone: str
    # A tab holding reference revenue totals to check the metric against (None = no check)
    revenue_tab: str | None = None
    monthly_tabs: tuple[MonthlyTabSpec, ...] = ()
    # The company's own hiring, kept out of client counts (new clients, new roles)
    internal_clients: tuple[str, ...] = ()


def _optional(env: Mapping[str, str], key: str) -> str | None:
    """Return the value, or None when it is missing or only whitespace."""
    value = env.get(key, "").strip()
    return value or None


def _id_list(env: Mapping[str, str], key: str) -> tuple[str, ...]:
    """A comma-separated list of Slack IDs; blanks are dropped."""
    return tuple(part.strip() for part in env.get(key, "").split(",") if part.strip())


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from a mapping, or from .env plus the real environment."""
    if env is None:
        load_dotenv()
        env = os.environ

    api_key = _optional(env, "ANTHROPIC_API_KEY")
    if api_key is None:
        raise ValueError("ANTHROPIC_API_KEY is not set. Add it to .env (see .env.example).")

    profile = _optional(env, "ASKDATA_PROFILE") or DEFAULT_PROFILE

    snowflake = {}
    for key in env:
        value = _optional(env, key)
        if key.startswith(SNOWFLAKE_PREFIX) and value is not None:
            snowflake[key[len(SNOWFLAKE_PREFIX):].lower()] = value

    return Settings(
        profile=profile,
        profile_dir=Path("profiles") / profile,
        anthropic_api_key=api_key,
        model=_optional(env, "ASKDATA_MODEL") or DEFAULT_MODEL,
        platform_dsn=_optional(env, "PLATFORM_DSN"),
        signals_dsn=_optional(env, "SIGNALS_DSN"),
        google_credentials_file=_optional(env, "GOOGLE_CREDENTIALS_FILE"),
        slack_bot_token=_optional(env, "SLACK_BOT_TOKEN"),
        slack_app_token=_optional(env, "SLACK_APP_TOKEN"),
        slack_channels=_id_list(env, "ASKDATA_SLACK_CHANNELS"),
        slack_users=_id_list(env, "ASKDATA_SLACK_USERS"),
        snowflake=snowflake,
    )


def load_profile(profile_dir: Path) -> Profile:
    """Read profiles/<name>/profile.yaml into a Profile."""
    path = profile_dir / "profile.yaml"
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    tabs = {}
    for tab_name, spec in (raw.get("tabs") or {}).items():
        tabs[tab_name] = TabSpec(
            table=spec["table"],
            header_row=spec["header_row"],
            id_column=spec["id_column"],
        )

    return Profile(
        name=raw["name"],
        sheet_id=raw.get("sheet_id"),
        tabs=tabs,
        targets=raw.get("targets") or {},
        sql_allowlist=raw.get("sql_allowlist") or {},
        glossary=raw.get("glossary") or "",
        refresh_minutes=raw.get("refresh_minutes", 30),
        timezone=raw.get("timezone", "UTC"),
        revenue_tab=raw.get("revenue_tab"),
        internal_clients=tuple(raw.get("internal_clients") or ()),
        monthly_tabs=tuple(
            MonthlyTabSpec(
                sheet_id=spec["sheet_id"],
                tab_format=spec["tab_format"],
                table=spec["table"],
                header_row=spec.get("header_row", 1),
                columns=dict(spec["columns"]),
                months_back=spec.get("months_back", 1),
            )
            for spec in (raw.get("monthly_tabs") or [])
        ),
    )
