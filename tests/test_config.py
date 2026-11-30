from pathlib import Path

import pytest

from askdata.config import load_settings


def test_load_settings_defaults():
    s = load_settings({"ANTHROPIC_API_KEY": "k"})
    assert s.profile == "demo"
    assert s.model == "claude-sonnet-5-5"
    assert s.platform_dsn is None


def test_profile_dir_follows_the_profile_name():
    s = load_settings({"ANTHROPIC_API_KEY": "k", "ASKDATA_PROFILE": "acme"})
    assert s.profile_dir == Path("profiles/acme")


def test_load_settings_requires_api_key():
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        load_settings({})


def test_blank_values_count_as_missing():
    s = load_settings({"ANTHROPIC_API_KEY": "k", "PLATFORM_DSN": "  "})
    assert s.platform_dsn is None


def test_snowflake_settings_are_collected_without_the_prefix():
    s = load_settings({"ANTHROPIC_API_KEY": "k", "SNOWFLAKE_ACCOUNT": "abc", "SNOWFLAKE_USER": "u"})
    assert s.snowflake == {"account": "abc", "user": "u"}


def test_slack_allowlists_are_comma_separated_ids():
    settings = load_settings({"ANTHROPIC_API_KEY": "k", "ASKDATA_SLACK_CHANNELS": "C1, C2 ,",
                              "ASKDATA_SLACK_USERS": "U1"})
    assert settings.slack_channels == ("C1", "C2") and settings.slack_users == ("U1",)


def test_slack_allowlists_default_to_empty():
    settings = load_settings({"ANTHROPIC_API_KEY": "k"})
    assert settings.slack_channels == () and settings.slack_users == ()
