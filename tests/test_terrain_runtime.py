"""v4.5 terrain runtime: raster support capability, the exact import error, and terrain discovery
status that never says "not found" when raster support is unavailable. The Docker image itself is
tested in CI (job `docker`: `python -m ngm3d.cli terrain-check` inside the deployment image)."""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.terrain import build_terrain
from ngm3d.terrain import capability
from ngm3d.terrain.build import category_outcome, raster_outcome, raster_role
from ngm3d.terrain.classify import descend_folder, keep_file

ROOT = Path(__file__).resolve().parents[1]
LIBEXPAT = "libexpat.so.1: cannot open shared object file: No such file or directory"


@pytest.fixture
def broken_rasterio(monkeypatch):
    """`import rasterio` fails the way it did on Render (bundled GDAL needs the system Expat)."""
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "rasterio" or name.startswith("rasterio."):
            raise ImportError(LIBEXPAT, path="/usr/local/lib/python3.12/site-packages/rasterio/_base.so")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    capability.probe(refresh=True)
    yield
    monkeypatch.setattr(builtins, "__import__", real)
    capability.probe(refresh=True)


def test_capability_of_this_environment():
    st = capability.probe(refresh=True)
    assert st["rasterio_available"] and st["GTiff_driver"] and st["COG_read_support"] and st["terrain_enabled"]
    assert st["rasterio_version"] and st["gdal_version"] and st["import_error"] is None
    assert isinstance(st["ECW_read_support"], bool)


def test_missing_dependency_is_diagnosed_not_called_not_installed(broken_rasterio):
    st = capability.probe()
    assert not st["rasterio_available"] and not st["terrain_enabled"]
    assert st["import_error"].startswith("ImportError: libexpat.so.1")
    msg = capability.unavailable_message(st)
    assert "installed but could not be loaded" in msg and "libexpat.so.1" in msg and "not installed" not in msg
    assert "/usr/local" not in capability.log_line(st)  # library names only, no host paths


def test_module_not_found_is_reported_as_not_installed():
    st = {"rasterio_available": False, "GTiff_driver": False,
          "import_error": "ModuleNotFoundError: No module named 'rasterio'"}
    assert capability.unavailable_message(st) == "Raster support (rasterio/GDAL) is not installed on the server."


def test_rasters_are_found_but_unsupported_when_runtime_is_missing(broken_rasterio):
    con = InMemoryConnector("1RuntimeFolder00000000000000000", "R",
                            {"6. Drone/dem.tif": b"II*\0dem", "6. Drone/orthomosaic.tif": b"II*\0ortho",
                             "6. Drone/FeOx_index.tif": b"II*\0feox"})
    root = con.resolve("https://drive.google.com/drive/folders/1RuntimeFolder00000000000000000")
    files = con.list_tree(root, keep_file, descend_folder)
    collars = pd.DataFrame({"Hole_ID": ["H1"], "Easting": [500000.0], "Northing": [4500000.0],
                            "Elevation": [1000.0], "Elevation_Source": ["SURVEY_MEASURED"]})
    r = build_terrain(con, files, collars, {"status": "STATED_IN_SOURCE", "epsg": 32648})
    assert r.status == "UNSUPPORTED_RUNTIME" and "libexpat.so.1" in r.message and con.range_bytes == 0
    roles = {x["name"]: raster_role(x) for x in r.rasters}
    assert roles["dem.tif"] == "dem" and roles["orthomosaic.tif"] == "ortho" and roles["FeOx_index.tif"] == ""
    assert {raster_outcome(x) for x in r.rasters if raster_role(x)} == {"UNSUPPORTED"}
    dem = [x for x in r.rasters if raster_role(x) in ("dem", "dsm")]
    assert category_outcome(dem, searched=True, search_complete=True) == "UNSUPPORTED"


def test_category_outcomes_never_claim_not_found_prematurely():
    assert category_outcome([], searched=False, search_complete=False) == "NOT_SEARCHED"
    assert category_outcome([], searched=True, search_complete=False) == "SEARCH_INCOMPLETE"
    assert category_outcome([], searched=True, search_complete=True) == "NOT_FOUND"
    rows = [{"status": "OK", "alignment": "NO_OVERLAP", "role": "dem"},
            {"status": "OK", "alignment": "RASTER_CRS_MISSING", "role": "dem"}]
    assert category_outcome(rows, searched=True, search_complete=True) == "INCOMPATIBLE_CRS"
    assert raster_outcome({"status": "TIME_LIMIT"}) == "RESOURCE_LIMIT"
    assert raster_outcome({"status": "OK", "note": "WINDOW_TOO_LARGE: export a COG"}) == "RESOURCE_LIMIT"
    assert raster_outcome({"status": "OK", "alignment": "SAME_CRS", "used_for": ["terrain"]}) == "LOADED"
    assert raster_outcome({"status": "OK", "alignment": "SAME_CRS"}) == "FOUND"


def test_smoke_self_test_reads_geotiff_and_cog():
    out = capability.smoke()
    assert out["ok"], out["checks"]
    assert set(out["checks"]) >= {"geotiff_metadata", "crs", "raster_window", "nodata", "overviews", "cog_read",
                                  "rgb_bands", "drive_range_read_dem_sampling_and_texture"}
    assert out["cog_layout"] == "COG"  # written by GDAL's COG driver, read back through GTiff
    assert out["drive_path"]["dem_derived_z"] == 1020.0


def test_terrain_check_cli_and_startup_probe_process():
    env = {"PYTHONPATH": str(ROOT / "src")}
    import os

    env = {**os.environ, **env}
    out = subprocess.run([sys.executable, "-m", "ngm3d.terrain.capability"], capture_output=True, env=env,
                         timeout=120, check=True)
    st = json.loads(out.stdout.decode().strip().splitlines()[-1])
    assert st["terrain_enabled"] is True
    q = subprocess.run([sys.executable, "-m", "ngm3d.cli", "terrain-check", "--quick"], capture_output=True, env=env,
                       timeout=120)
    assert q.returncode == 0 and json.loads(q.stdout)["capability"]["GTiff_driver"] is True


def test_dockerfile_installs_the_gdal_system_library_and_checks_the_import():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "libexpat1" in text and "import rasterio" in text
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "rasterio" in req
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "docker build" in ci and "terrain-check" in ci and "--memory=512m" in ci


# ----------------------------------------------------------------------------- memory budget (v4.5)
def test_memory_plan_fits_the_grid_to_the_headroom(monkeypatch):
    from ngm3d.terrain.build import memory_plan

    monkeypatch.delenv("NGM_TERRAIN_MEMORY_LIMIT_MB", raising=False)

    cfg = {"grid_max_cells": 320, "memory_limit_mb": 470, "gdal_cache_mb": 64, "memory_reserve_mb": 24}
    ok = memory_plan(cfg, 1, rss_mb=200.0)
    assert ok["status"] == "OK" and ok["grid"] == 320 and ok["headroom_mb"] == 182.0
    tight = memory_plan(cfg, 6, rss_mb=362.0)  # 20 MB headroom for 6 patches
    assert tight["status"] == "REDUCED" and 64 <= tight["grid"] < tight["grid_requested"]
    full = memory_plan(cfg, 1, rss_mb=440.0)  # the v4.4 production peak: no room for a grid
    assert full["status"] == "RESOURCE_LIMIT" and full["grid"] == 0 and full["headroom_mb"] < 0
    assert memory_plan(cfg, 1, rss_mb=None)["status"] == "NOT_MEASURED"  # never guessed
    assert memory_plan({**cfg, "memory_limit_mb": 0}, 1, rss_mb=999.0)["status"] == "NOT_MEASURED"


def test_memory_limit_env_override(monkeypatch):
    from ngm3d.terrain.build import memory_limit_mb

    monkeypatch.setenv("NGM_TERRAIN_MEMORY_LIMIT_MB", "300")
    assert memory_limit_mb({"memory_limit_mb": 470}) == 300.0
    monkeypatch.setenv("NGM_TERRAIN_MEMORY_LIMIT_MB", "0")
    assert memory_limit_mb({"memory_limit_mb": 470}) is None


@pytest.mark.skipif(not capability.probe()["rasterio_available"], reason="rasterio not available here")
@pytest.mark.parametrize("rss, expect", [(440.0, "RESOURCE_LIMIT"), (362.0, "READY")])
def test_terrain_memory_limit_is_reported_not_an_oom(monkeypatch, rss, expect):
    import ngm3d.terrain.build as tb
    from ngm3d import config
    from tests.test_terrain_audit import _collars, _con, geotiff, surface

    big = {**config.system()["terrain"], "grid_max_cells": 600}  # 20 MB headroom fits ~467 x 467 vertices
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: big)
    monkeypatch.setenv("NGM_TERRAIN_MEMORY_LIMIT_MB", "470")
    monkeypatch.setattr(tb, "memory_mb", lambda: (rss, rss))
    con, files = _con({"dem.tif": geotiff(surface())})
    r = tb.build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648},
                         area_holes=set(_collars()["Hole_ID"]))  # v5.1: area detail on selection
    assert r.status == expect and r.memory["rss_mb"] == rss and r.memory["limit_mb"] == 470.0
    if expect == "RESOURCE_LIMIT":
        assert not r.patches and "470 MB" in r.message and "440.0 MB" in r.message
        row = next(x for x in r.rasters if x["name"] == "dem.tif")
        assert "MEMORY_LIMIT" in row["note"] and tb.raster_outcome(row) == "RESOURCE_LIMIT"
        assert tb.category_outcome([row], searched=True, search_complete=True) == "RESOURCE_LIMIT"
        assert r.filled is not None  # DEM sampling of collar elevations is a few pixels, done before grids
    else:  # small headroom: a coarser real DEM grid, never a fake surface
        assert r.memory["status"] == "REDUCED" and r.patches
        area = [p for p in r.patches if not p.get("overview")][0]
        assert max(area["nx"], area["ny"]) <= r.memory["grid"] + 1
        assert any("reduced" in h for h in r.hints)


@pytest.mark.skipif(not capability.probe()["rasterio_available"], reason="rasterio not available here")
def test_engine_keeps_drillholes_when_terrain_memory_is_short(monkeypatch):
    import ngm3d.terrain.build as tb
    from tests.test_terrain_audit import DRONE, alpha_with, geotiff, run, surface

    monkeypatch.setenv("NGM_TERRAIN_MEMORY_LIMIT_MB", "470")
    monkeypatch.setattr(tb, "memory_mb", lambda: (450.0, 450.0))
    res = run(alpha_with({f"{DRONE}/dem.tif": geotiff(surface(), nodata=-9999.0)}))
    assert res.ok and res.summary["holes_absolute_3d"] >= 5 and res.summary["terrain_status"] == "RESOURCE_LIMIT"
    rep = {s["key"]: s["status"] for s in res.diagnostic["stages"]}
    assert rep["E"] == "RESOURCE_LIMIT" and rep["B"] == "DONE"
    dem = next(s for s in res.discovery["steps"] if s["key"] == "dem")
    assert dem["outcome"] == "RESOURCE_LIMIT"
    assert res.terrain_report["memory"]["status"] == "RESOURCE_LIMIT"
