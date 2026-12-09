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


_TRUE = ("1", "true", "yes", "on")


def legacy_raster_terrain() -> bool:
    """v4.9: are project rasters (DEM / orthophoto) read at all? Off by default - the geographical view is
    Google Maps in the browser. Env NGM_LEGACY_RASTER_TERRAIN (1/0) overrides config terrain.legacy_raster_enabled."""
    env = (os.environ.get("NGM_LEGACY_RASTER_TERRAIN") or "").strip().lower()
    if env:
        return env in _TRUE
    return bool((system().get("terrain") or {}).get("legacy_raster_enabled", False))


def maps_settings(env: dict[str, str] | None = None) -> dict[str, Any]:
    """v4.9 Google Maps (browser) settings: the browser API key and map ID come from the environment only."""
    env = os.environ if env is None else env
    m = system().get("maps") or {}
    key = (env.get("NGM_GOOGLE_MAPS_API_KEY") or "").strip()
    return {"key": key, "map_id": (env.get("NGM_GOOGLE_MAPS_MAP_ID") or "").strip(),
            "version": (env.get("NGM_GOOGLE_MAPS_VERSION") or str(m.get("version") or "weekly")).strip(),
            "elevation": bool(m.get("elevation", True)), "maps3d": bool(m.get("maps3d", True)),
            "trace_points_per_hole": int(m.get("trace_points_per_hole", 60))}
