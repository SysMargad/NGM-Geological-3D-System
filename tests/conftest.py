"""Shared test fixtures. Every dataset used here is SYNTHETIC and generated in memory; processing
never writes files (tests/test_acceptance.py and tests/test_server.py prove it)."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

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
