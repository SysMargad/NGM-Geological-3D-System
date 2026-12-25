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


def raster_terrain() -> bool:
    """Are project rasters (DEM / orthophoto from the project folder and the central DEM repositories) read?
    v5.0: ON by default - the actual project DEM and orthophoto are the terrain of the 3D view (v4.9 had them
    off for Google Maps). Env NGM_RASTER_TERRAIN (1/0) - or the v4.9 name NGM_LEGACY_RASTER_TERRAIN - overrides
    config terrain.raster_enabled."""
    for name in ("NGM_RASTER_TERRAIN", "NGM_LEGACY_RASTER_TERRAIN"):
        env = (os.environ.get(name) or "").strip().lower()
        if env:
            return env in _TRUE
    t = system().get("terrain") or {}
    return bool(t.get("raster_enabled", t.get("legacy_raster_enabled", True)))


legacy_raster_terrain = raster_terrain  # v4.9 name


def auto_settings() -> dict[str, Any]:
    """v5.0 one-click coordinator (config `auto`): follow-up steps of one Generate run, each bounded."""
    a = dict(system().get("auto") or {})
    env = (os.environ.get("NGM_AUTO_CONTINUE") or "").strip().lower()
    if env:
        a["enabled"] = env in _TRUE
    return {"enabled": bool(a.get("enabled", True)), "max_batches": int(a.get("max_batches", 12)),
            "run_minutes": float(a.get("run_minutes", 60)), "terrain_retries": int(a.get("terrain_retries", 1)),
            "min_step_s": float(a.get("min_step_s", 60))}


def default_source(env: dict[str, str] | None = None) -> str | None:
    """v5.3 the deployment's default project link (env NGM_DEFAULT_SOURCE_URL - a deployment setting, never in the
    repository): the page opens it after sign-in without the link being typed. Only a Google Drive folder link is
    accepted; anything else is ignored (None)."""
    env = os.environ if env is None else env
    url = (env.get("NGM_DEFAULT_SOURCE_URL") or "").strip()
    if not url:
        return None
    from .connectors.urls import parse_drive_url
    try:
        ref = parse_drive_url(url)
    except Exception:  # noqa: BLE001 - an invalid setting is ignored, never a failure of the page
        return None
    return url if getattr(ref, "kind", None) == "folder" else None


def maps_settings(env: dict[str, str] | None = None) -> dict[str, Any]:
    """v4.9 Google Maps (browser) settings: the browser API key and map ID come from the environment only.
    v5.0: optional and OFF unless NGM_GOOGLE_MAPS_ENABLED=1 is set together with a key - never required."""
    env = os.environ if env is None else env
    m = system().get("maps") or {}
    on = (env.get("NGM_GOOGLE_MAPS_ENABLED") or "").strip().lower()
    enabled = on in _TRUE if on else bool(m.get("enabled", False))
    key = (env.get("NGM_GOOGLE_MAPS_API_KEY") or "").strip() if enabled else ""
    return {"key": key, "enabled": enabled, "map_id": (env.get("NGM_GOOGLE_MAPS_MAP_ID") or "").strip(),
            "version": (env.get("NGM_GOOGLE_MAPS_VERSION") or str(m.get("version") or "weekly")).strip(),
            "elevation": bool(m.get("elevation", True)), "maps3d": bool(m.get("maps3d", True)),
            "trace_points_per_hole": int(m.get("trace_points_per_hole", 60))}
