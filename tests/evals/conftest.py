from pathlib import Path

import pytest

from askdata.config import load_profile, load_settings
from askdata.semantic.catalog import load_catalog
from askdata.sources.sheet import refresh
from askdata.store import DuckDBEngine

CATALOG_PATH = Path("engine/askdata/semantic/metrics.yaml")


@pytest.fixture(scope="session")
def catalog():
    return load_catalog(CATALOG_PATH)


@pytest.fixture(scope="session")
def eval_engine(catalog):
    """The profile's real data, loaded once for the whole eval run."""
    settings = load_settings()
    profile = load_profile(settings.profile_dir)
    engine = DuckDBEngine()
    report = refresh(engine, profile, settings, catalog)
    if report.error:
        pytest.fail(f"Could not load the data: {report.error}")
    return engine
