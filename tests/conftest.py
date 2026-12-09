"""Shared test fixtures. Every dataset used here is SYNTHETIC and generated in memory; processing
never writes files (tests/test_acceptance.py and tests/test_server.py prove it)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# The table-reading memory guard compares the host's real process memory with a limit meant for
# the 512 MB cloud instance; a long test session must not trip it by accident. The guard itself is
# tested with explicit limits (tests/test_memory_bounds.py).
os.environ.setdefault("NGM_RSS_SOFT_LIMIT_MB", "0")
os.environ.setdefault("NGM_TERRAIN_MEMORY_LIMIT_MB", "0")  # same for the terrain memory plan
# v4.8 job admission (ngm3d/memory.py): the test process is not a 512 MB instance. The budget itself is
# tested with a replaced probe and these variables removed (tests/test_memory_budget.py).
for _k in ("TARGET", "SOFT", "HARD"):
    os.environ.setdefault(f"NGM_MEMORY_{_k}_MB", "100000")
# v5.0: project rasters are read by default again (the v4.9 raster-free mode is tested explicitly with
# NGM_RASTER_TERRAIN=0 in tests/test_raster_free.py). No inherited switch may change the default here.
os.environ.pop("NGM_LEGACY_RASTER_TERRAIN", None)
os.environ.pop("NGM_RASTER_TERRAIN", None)
# no Google Maps browser key in tests unless a test sets one (never a real key); the map is optional and
# off by default in v5.0 (tests/test_google_maps.py enables it explicitly)
for _k in ("NGM_GOOGLE_MAPS_API_KEY", "NGM_GOOGLE_MAPS_ENABLED", "NGM_AUTO_CONTINUE"):
    os.environ.pop(_k, None)

from ngm3d.connectors import InMemoryConnector
from ngm3d.engine import ModelResult, ProcessRequest, process
from tests.fixtures import synthetic as syn


@pytest.fixture
def alpha_connector() -> InMemoryConnector:
    return InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files())


@pytest.fixture
def beta_connector() -> InMemoryConnector:
    return InMemoryConnector(syn.BETA_FOLDER_ID, syn.BETA_NAME, syn.beta_files())


@pytest.fixture
def isolated_tempdir(tmp_path: Path, monkeypatch):
    """Route every tempfile call to an empty directory so tests can prove nothing is left behind."""
    d = tmp_path / "system-temp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def run(connector, url: str, **kw) -> ModelResult:
    """Process a source in memory exactly as the dashboard does."""
    return process(connector, ProcessRequest(source_url=url, **kw))


@pytest.fixture(scope="session")
def alpha_result() -> ModelResult:
    res = run(InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files()), syn.ALPHA_URL)
    assert res.ok, res.message
    return res


@pytest.fixture(scope="session")
def beta_result() -> ModelResult:
    res = run(InMemoryConnector(syn.BETA_FOLDER_ID, syn.BETA_NAME, syn.beta_files()), syn.BETA_URL)
    assert res.ok, res.message
    return res
