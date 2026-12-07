"""Configuration loading. All dataset-independent behaviour lives in config/*.yaml."""

from __future__ import annotations

import copy
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]

CONFIG_FILES = ("system", "schema_aliases", "instrument_profiles", "visualization", "qaqc_rules")


def config_dir() -> Path:
    env = os.environ.get("NGM_CONFIG_DIR")
    return Path(env) if env else REPO_ROOT / "config"


@lru_cache(maxsize=None)
def _load(name: str, directory: str) -> dict[str, Any]:
    path = Path(directory) / f"{name}.yaml"
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load(name: str) -> dict[str, Any]:
    """Return a deep copy so callers can never mutate the cached configuration."""
    if name not in CONFIG_FILES:
        raise KeyError(f"Unknown config file: {name}")
    return copy.deepcopy(_load(name, str(config_dir())))


def system() -> dict[str, Any]:
    return load("system")


def aliases() -> dict[str, Any]:
    return load("schema_aliases")


def instruments() -> dict[str, Any]:
    return load("instrument_profiles")


def visualization() -> dict[str, Any]:
    return load("visualization")


def qaqc() -> dict[str, Any]:
    return load("qaqc_rules")


def engine_version() -> str:
    return str(system().get("engine_version", "0.0.0"))


def template_id() -> str:
    return str(system().get("visualization_template", "NGM-3D-v1"))
