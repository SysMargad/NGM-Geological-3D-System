"""v5.0: loading another exploration area's terrain onto the loaded model.

The drillhole model does not change when only another area's terrain is read (same collars, collar CRS and
DEM elevations - every collar is sampled by the first terrain run), so an area load unpacks the collar table
only and reuses the session's model instead of rebuilding it from all value tables: on a 512 MB instance the
full rebuild next to the loaded model was refused by the memory budget (CI memory job, 856,800 values).
Synthetic workload only (tests/fixtures/workload.py)."""

from __future__ import annotations

import pytest

pytest.importorskip("rasterio")

from ngm3d import engine  # noqa: E402
from ngm3d.engine import ProcessRequest, area_reuse, process, terrain_update  # noqa: E402


@pytest.fixture()
def run(monkeypatch):
    """The 6-hole workload (three areas 2.5 km apart, one hole without a collar RL), stated CRS, collar
    groups split at 1 km so the areas are separate terrain groups. v5.1: the first run reads the coarse DEM
    overview around all groups and no area in detail (detail is read when an area is selected)."""
    from ngm3d import config
    from tests.fixtures import workload as wl

    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", wl.REPO_URL)
    cached = config._load("system", str(config.config_dir()))["terrain"]  # system() returns copies
    monkeypatch.setitem(cached, "cluster_distance_m", 1000)
    con = wl.connector(wl.dem_bytes(300), n_holes=6, rasters=wl.raster_files(ecw=False))
    req = ProcessRequest(source_url=wl.URL, mapping={"crs": {"epsg": wl.EPSG, "confirmed_by": "test"}})
    first = process(con, req, retain=True)
    assert first.ok and first.terrain_report["status"] in ("READY", "PARTIAL")
    return con, first


def _unloaded_area(res) -> str:
    groups = res.terrain_report["groups"]
    loaded = {a for g in groups if g["loaded"] for a in g["areas"]}
    assert len(groups) >= 3, groups
    return next(a for g in groups if not g["loaded"] for a in g["areas"] if a not in loaded)


def _loaded(res) -> int:
    return sum(1 for g in res.terrain_report["groups"] if g["loaded"])


def test_area_load_reuses_the_model_and_unpacks_the_collars_only(run, monkeypatch):
    con, first = run
    area = _unloaded_area(first)
    assert area_reuse(first.retained, area, model=first)
    finish, unpacked = [], []
    real_finish, real_unpack = engine._finish, engine._unpack_frame
    monkeypatch.setattr(engine, "_finish", lambda *a, **kw: finish.append(1) or real_finish(*a, **kw))
    monkeypatch.setattr(engine, "_unpack_frame", lambda p: unpacked.append(p["n"]) or real_unpack(p))
    res = terrain_update(con, first.retained, area=area, model=first)
    assert res.ok, res.message
    assert finish == []  # the drillhole model is not rebuilt
    assert unpacked == [first.retained["tables"]["collars"][1]["n"]]  # the collar table, nothing else
    assert res.payload_gz is first.payload_gz and res.model_config == first.model_config  # the same model
    assert res.audit == first.audit and res.geo_context == first.geo_context
    assert _loaded(res) > _loaded(first) and res.summary["terrain_patches"] > first.summary["terrain_patches"]
    assert res.summary["collars_dem_derived"] == first.summary["collars_dem_derived"] == 1
    assert res.terrain_gz and res.terrain_gz != first.terrain_gz
    # report: sections 1 and 7 describe the new terrain, the drillhole sections are unchanged
    assert res.report_md.split("## 3.")[1].split("## 7.")[0] == first.report_md.split("## 3.")[1].split("## 7.")[0]
    sec7 = res.report_md.split("## 7.")[1].split("## 8.")[0]
    assert sec7 != first.report_md.split("## 7.")[1].split("## 8.")[0] and f"**{res.terrain_report['status']}**" in sec7
    steps = {s["key"]: s for s in res.discovery["steps"]}
    assert steps["terrain"]["count"] == res.summary["terrain_patches"] and [s["key"] for s in res.discovery["steps"]] == [
        s["key"] for s in first.discovery["steps"]]
    # the session context keeps every packed table (a later load / Retry terrain / Continue still has them)
    assert set(res.retained["tables"]) == set(first.retained["tables"])
    assert res.retained["tables"]["values"] is first.retained["tables"]["values"]
    # the next area: again onto the (reused) model
    res3 = terrain_update(con, res.retained, area=_unloaded_area(res), model=res)
    assert res3.ok and _loaded(res3) > _loaded(res) and finish == [] and res3.payload_gz is first.payload_gz


def test_a_full_retry_or_a_crs_still_rebuilds(run):
    con, first = run
    area = _unloaded_area(first)
    assert not area_reuse(first.retained, None, model=first)  # Retry terrain (all of it)
    assert not area_reuse(first.retained, area, crs={"epsg": 32650}, model=first)  # a CRS to apply
    assert not area_reuse(first.retained, area, dem="file-id", model=first)  # a DEM choice
    assert not area_reuse(first.retained, area, model=None)  # no loaded model
    other = engine.ModelResult("MODEL_READY", geo_context={"crs": {"epsg": 4326}})
    assert not area_reuse(first.retained, area, model=other)  # a model of another collar CRS


def test_new_dem_elevations_rebuild_the_model_when_memory_allows(run, monkeypatch):
    """A raster inspected only by this area load gives a DEM elevation to a collar the model has none for:
    the model changes, so it is rebuilt - admitted like any rebuild."""
    con, first = run
    area = _unloaded_area(first)
    prev = first.retained["ctx"]["terrain"]
    hole = next(iter(prev.filled))
    prev.filled.pop(hole), prev.samples.pop(hole)  # as if the first run had not sampled this collar
    asked, finish = [], []
    monkeypatch.setattr(engine, "admit", lambda need, what, **kw: asked.append((need, what)) or {"ok": True})
    real_finish = engine._finish
    monkeypatch.setattr(engine, "_finish", lambda *a, **kw: finish.append(1) or real_finish(*a, **kw))
    res = terrain_update(con, first.retained, area=area, model=first)
    assert res.ok and finish == [1]
    assert asked and asked[0][1] == "terrain_job" and asked[0][0] > 30
    assert hole in res.terrain_report["filled"] or res.summary["collars_dem_derived"] == 1


def test_new_dem_elevations_refused_keep_the_models_elevations(run, monkeypatch):
    con, first = run
    area = _unloaded_area(first)
    prev = first.retained["ctx"]["terrain"]
    hole = next(iter(prev.filled))
    prev.filled.pop(hole), prev.samples.pop(hole)
    refused = {"ok": False, "what": "terrain_job", "need_mb": 158.5, "used_mb": 300.0, "limit_mb": 420.0,
               "container_limit_mb": 512}
    monkeypatch.setattr(engine, "admit", lambda need, what, **kw: refused)
    finish = []
    real_finish = engine._finish
    monkeypatch.setattr(engine, "_finish", lambda *a, **kw: finish.append(1) or real_finish(*a, **kw))
    res = terrain_update(con, first.retained, area=area, model=first)
    assert res.ok and finish == [] and res.payload_gz is first.payload_gz
    assert _loaded(res) > _loaded(first)
    assert hole not in (res.terrain_report.get("filled") or {})  # the model's elevations, not new ones
    assert any("not rebuilt" in h and "Retry terrain" in h for h in res.terrain_report["hints"])


def test_a_crs_confirmed_during_an_area_load_is_a_full_admitted_rebuild(run, monkeypatch):
    con, first = run
    area = _unloaded_area(first)
    asked, finish = [], []
    monkeypatch.setattr(engine, "require", lambda need, what, **kw: asked.append(what) or {"ok": True})
    real_finish = engine._finish
    monkeypatch.setattr(engine, "_finish", lambda *a, **kw: finish.append(1) or real_finish(*a, **kw))
    res = terrain_update(con, first.retained, area=area, model=first,
                         crs_provider=lambda: {"epsg": 32650, "confirmed_by": "test"})
    assert asked == ["terrain_job"] and finish == [1]
    assert res.ok and res.geo_context["crs"]["epsg"] == 32650


def test_a_failed_area_load_leaves_the_model_as_it_was(run, monkeypatch):
    con, first = run
    area = _unloaded_area(first)

    def boom(*a, **kw):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(engine, "_with_terrain", boom)
    res = terrain_update(con, first.retained, area=area, model=first)
    assert not res.ok and res.error_code == "INTERNAL_ERROR"  # the server keeps the loaded model
    assert "previous model" in res.message


def test_report_refresh_without_changes_is_the_report(run):
    from ngm3d.validation.report import refresh_terrain
    _, first = run
    terrain = first.retained["ctx"]["terrain"]
    assert refresh_terrain(first.report_md, first.summary, terrain) == first.report_md
    assert refresh_terrain("no sections", first.summary, terrain) == "no sections"


# ------------------------------------------------------------------ server: the job's memory estimate
from ngm3d import memory  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_memory_budget import probe  # noqa: E402
from tests.test_progressive import RASTERS  # noqa: E402
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401
from tests.test_terrain_audit import alpha_with  # noqa: E402


def test_server_sizes_an_area_load_without_the_rebuild(start, monkeypatch):  # noqa: F811
    """The server admits an area load with the terrain-only estimate (config memory.terrain_area_job_mb)
    exactly when the engine will reuse the model - the same `area_reuse` answer."""
    from ngm3d.dashboard import server as srv_mod
    for k in ("TARGET", "SOFT", "HARD"):  # the configured budget (512 MB instance), not the test session's
        monkeypatch.delenv(f"NGM_MEMORY_{k}_MB", raising=False)
    _, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"], r
    seen = []
    monkeypatch.setattr(srv_mod, "area_reuse", lambda ctx, area, crs, dem, model: seen.append(
        (area, model is not None and model.ok)) or bool(area))
    memory.set_probe(probe(400.0))  # above soft: refused, the estimate is reported
    try:
        code, r = b.post("/api/terrain", {"area": "Fixture Area"})
        assert code == 503 and r["memory"]["need_mb"] == memory.job_need_mb("terrain_area") == 80.0
        code, r = b.post("/api/terrain", {"area": None})  # Retry terrain: the full rebuild estimate
        assert code == 503 and r["memory"]["need_mb"] != 80.0
        assert r["memory"]["need_mb"] == memory.job_need_mb("terrain", 0) or r["memory"]["need_mb"] > 30
    finally:
        memory.set_probe(None)
    assert seen == [("Fixture Area", True), (None, True)]
