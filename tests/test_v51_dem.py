"""v5.1 targeted DEM discovery and terrain loading (SYNTHETIC production-shaped data, tests/fixtures/production_shape.py).

The production failure: the project's repository DEM (striped, ~1.3 GB, elevations only over the survey footprints,
NoData elsewhere) was opened and then rejected by a content check that sampled ONE central window - NoData there -
and the rejected DEM then disappeared from the DEM category ("DEM: 0, not found"), while an ECW that needs no read
was cut by the 16-raster limit as "resource budget exceeded", and the run still said SUCCESS with E/F NOT_NEEDED.
These tests rebuild that shape (67 raster candidates, limited budgets, confirmed CRS, 12 collars without an RL)."""

from __future__ import annotations

import gzip
import json

import pytest

pytest.importorskip("rasterio")

from ngm3d import config  # noqa: E402
from ngm3d.engine import ProcessRequest, process, terrain_update  # noqa: E402
from tests.fixtures import production_shape as ps  # noqa: E402
from tests.fixtures import workload as wl  # noqa: E402

CRS = {"crs": {"epsg": wl.EPSG, "confirmed_by": "user"}}


@pytest.fixture()
def tcfg(monkeypatch):
    """Patch terrain config values for one test (config.system() returns copies; patch the cached dict)."""
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", wl.REPO_URL)
    cached = config._load("system", str(config.config_dir()))["terrain"]

    def setv(**kw):
        for k, v in kw.items():
            monkeypatch.setitem(cached, k, v)
    return setv


def run(con, mapping=None, **kw):
    return process(con, ProcessRequest(source_url=wl.URL, mapping=mapping if mapping is not None else CRS), **kw)


def rows(res) -> dict[str, dict]:
    return {r["name"]: r for r in res.terrain_report["rasters"]}


def stages(res) -> dict[str, dict]:
    return {s["key"]: s for s in res.summary.get("stages") or res.discovery.get("stages") or []}


# ----------------------------------------------------------------------------- the production shape
def test_production_shape_dem_is_inspected_first_survives_and_is_loaded(tcfg):
    tcfg(max_read_mb=200)  # a limited total budget; the purpose budgets stay as configured
    dem = ps.VirtualStripedDEM()  # fill -9999 WITHOUT a NoData tag
    con = ps.connector(dem=dem)
    assert ps.raster_count(con) == 69  # 65 project rasters + the repository's DEM, ECW and two other sites' DEMs
    res = run(con)
    assert res.ok, res.message
    tr = res.terrain_report
    st = rows(res)
    assert len(tr["rasters"]) == 67  # the other sites' DEMs match neither the name nor the collars: not candidates
    assert not any(r["name"].startswith("OtherSite") for r in tr["rasters"])
    # DEM first: the project-matched repository DEM is the first raster inspected
    first = tr["rasters"][0]
    assert first["name"] == ps.DEM_NAME and first["tier"] == 0 and first["repository_match"] == "name"
    # the content check found data at the collar positions - the centre and quadrants are NoData
    smp = first["sample"]
    assert first["status"] == "OK" and first["content"] == "elevation" and first["role"] == "dem"
    assert smp["collar_windows_with_data"] >= 1 and smp["windows_with_data"] == smp["collar_windows_with_data"]
    assert smp["nodata_undeclared"]["value"] == -9999.0 and smp["nodata_declared"] is None
    assert 1200 < smp["p2"] < smp["p98"] < 1400
    # the ECW is rejected before any read, with the conversion it needs - never "resource budget exceeded"
    ecw = st[ps.ECW_NAME]
    assert ecw["status"] == "ECW_DECODER_UNAVAILABLE" and ecw["bytes_read_mb"] == 0
    assert ecw["ecw"]["driver_registered"] is False and ecw["ecw"]["decode_verified"] is False
    assert ecw["conversion"]["code"] == "ORTHOPHOTO_CONVERSION_REQUIRED"
    # derived products by name are never opened
    derived = [r for r in tr["rasters"] if "FeOx" in r["name"] or "geology" in r["name"]]
    assert len(derived) == 28 and all(r["status"] == "DERIVED_PRODUCT" and r["bytes_read_mb"] == 0 for r in derived)
    # collar sampling right after the DEM validation: every collar inside has a value
    assert first["collars_in_bounds"] == 72 and first["collars_valid"] == 72
    assert first["sampling"]["status"] == "OK" and first["sampling"]["budget"] == "collar_sampling"
    # 12 collars without an RL -> DEM-derived; the 60 measured elevations are untouched
    s = res.summary
    assert s["collars_dem_derived"] == 12 and s["collars_measured_elevation"] == 60
    ce = {c["hole"]: c for c in tr["collar_elevations"]}
    assert len(ce) == 72
    holes = wl.holes(72)
    for h, (e, n, z, *_r) in holes.items():
        c = ce[h]
        assert c["coverage"] == "VALID" and abs(c["sampled_elevation"] - dem.value_at(e, n)) < 0.05
        if z is None:
            assert c["final_source"] == "DEM_DERIVED" and c["final_elevation"] == c["sampled_elevation"]
        else:
            assert c["final_source"] == "SURVEY_MEASURED" and c["final_elevation"] == z and c["original_elevation"] == z
    # lightweight terrain: one coarse (~20 m) surface, no -9999 pits, read in parts (never the whole file)
    patches = json.loads(gzip.decompress(res.terrain_gz))["patches"]
    assert [p.get("overview") for p in patches] == [True] and patches[0]["cell"] >= 20
    assert 1200 < patches[0]["z_min"] < patches[0]["z_max"] < 1400 and patches[0]["hs"]
    assert patches[0]["nx"] * patches[0]["ny"] <= 401 * 401
    assert dem.served < 0.1 * dem.size and tr["bytes_read_mb"] < 150
    # separate budgets, each within its cap
    for name, b in tr["budgets"].items():
        assert b["budget_mb"] is None or b["used_mb"] <= b["budget_mb"], name
    assert tr["budgets"]["dem_terrain"]["used_mb"] > 0 and tr["budgets"]["collar_sampling"]["used_mb"] > 0
    # statuses: DEM loaded, orthophoto draped on the overview (v5.2), collar elevations recovered, unified 3D
    sx = s["statuses"]
    assert sx["dem"]["status"] == "LOADED" and sx["collar_elevation"]["status"] == "RECOVERED"
    assert sx["ortho"]["status"] == "LOADED" and sx["unified"]["status"] == "MODEL_READY_WITH_TERRAIN"
    assert sx["unified"]["texture"] == "ORTHOPHOTO" and patches[0]["texture"] == "ortho" and patches[0]["rgb"]
    assert patches[0]["coverage_texture"] > 0 and tr["budgets"]["ortho_texture"]["requests"] > 0
    al = tr["alignment"]
    assert al and al[0]["checks"]["crs"]["ok"] and al[0]["checks"]["orientation"]["north_up"] is True
    assert al[0]["checks"]["rgb_bands"]["bands"] >= 3 and al[0]["checks"]["terrain"]["patches"] == ["OV"]
    assert s["run_status"] == "COMPLETE_SUCCESS" and s["run_label"] == "COMPLETE_SUCCESS"
    assert sx["pxrf"]["status"] == "PXRF_READY" and sx["assay_graph"]["status"] == "ASSAY_GRAPH_READY"
    cand = tr["dem_candidates"][0]
    assert cand["name"] == ps.DEM_NAME and cand["decision"] == "SELECTED" and cand["first_failed"] is None
    assert cand["layout"] == "STRIPED" and cand["size_mb"] > 1200 and cand["bytes_read_mb"] > 0
    stg = stages(res)
    assert stg["E"]["status"] == "DONE" and stg["G"]["status"] == "DONE"
    assert stg["F"]["status"] == "DONE"  # v5.2: the orthophoto is draped on the overview at Generate
    assert all(x["status"] != "NOT_NEEDED" for x in stg.values())
    # v5.2: the eight stages in dependency order, all completed, DEM and orthophoto before pXRF
    rs = res.run_stages["stages"]
    assert [x["key"] for x in rs] == ["discovery", "collars", "dem", "ortho", "geometry", "pxrf", "unified",
                                      "validation"]
    assert all(x["state"] == "COMPLETED" for x in rs), [(x["key"], x["state"], x["reason"]) for x in rs]
    assert [x["key"] for x in sorted(rs, key=lambda x: x["order"])] == [x["key"] for x in rs]
    assert res.run_stages["finished"] and not res.run_stages["concurrent"]
    dem_step = next(x for x in res.discovery["steps"] if x["key"] == "dem")
    assert dem_step["outcome"] == "LOADED" and dem_step["count"] >= 1


def test_the_old_single_central_window_finds_no_data_in_this_dem():
    """The root cause, reproduced: the centre and quadrants of the DEM's bounding box are NoData; only windows at
    the collar positions hold elevations."""
    from ngm3d.models import SourceFile
    from ngm3d.terrain.build import _content
    from ngm3d.terrain.drive_io import DriveRasterIO, ReadBudget, gdal_env

    dem = ps.VirtualStripedDEM()

    class Con:
        def fetch_range(self, sf, s, e):
            return dem.read(s, e)
    sf = SourceFile("v", ps.DEM_NAME, "", "image/tiff", dem.size)
    rio = DriveRasterIO(Con(), ReadBudget(64 * 1048576, 60), 8, 512, 4)
    with gdal_env(), rio.open(sf, []) as ds:
        content, st = _content(ds, 8.0, None, "elevation")
        assert content == "empty_sample" and st["windows"] == 5 and st["windows_with_data"] == 0
        content, st = _content(ds, 8.0, [(e, n) for e, n, *_ in wl.holes(12).values()], "elevation")
        assert content == "elevation" and st["collar_windows_with_data"] == st["collar_windows"] == 8
    assert dem.served < 32 * 1048576


@pytest.mark.parametrize("declared", [True, False])
def test_declared_and_undeclared_nodata_are_masked_in_the_terrain(tcfg, declared):
    dem = ps.VirtualStripedDEM(fill=-3.4028234663852886e38 if not declared else -9999.0, declare_nodata=declared)
    res = run(ps.connector(n_holes=12, dem=dem, rasters={}))
    assert res.ok and res.terrain_report["statuses"]["dem"]["status"] == "LOADED"
    p = json.loads(gzip.decompress(res.terrain_gz))["patches"][0]
    vals = [v for v in p["z"] if v is not None]
    assert vals and min(vals) > 1100 and max(vals) < 1400  # no fill value averaged into the footprint edges
    assert p["coverage_dem"] < 0.9  # NoData stays NoData - nothing invented between the footprints


# ----------------------------------------------------------------------------- budgets
def test_low_priority_rasters_cannot_exhaust_the_dem_budget(tcfg):
    budgets = dict(config.system()["terrain"]["budgets"])
    tcfg(budgets={**budgets, "ortho_inspect": {"mb": 0.05}}, max_rasters_inspected=40)
    res = run(ps.connector(n_holes=12))
    st = rows(res)
    tiles = [r for r in res.terrain_report["rasters"] if "ortho_tile" in r["name"]]
    assert any(r["status"] == "READ_BUDGET_EXCEEDED" and "orthophoto / other raster inspection" in r["note"]
               for r in tiles)
    assert st[ps.DEM_NAME]["status"] == "OK" and res.terrain_report["statuses"]["dem"]["status"] == "LOADED"
    assert res.terrain_report["budgets"]["ortho_inspect"]["exhausted"] == "READ_BUDGET_EXCEEDED"
    assert res.summary["collars_dem_derived"] == 2


def test_an_exhausted_dem_budget_is_the_reported_blocking_reason(tcfg):
    budgets = dict(config.system()["terrain"]["budgets"])
    tcfg(budgets={**budgets, "dem_inspect": {"mb": 0.05}})
    res = run(ps.connector(n_holes=12))
    assert res.ok  # the drillhole model never depends on terrain
    dem = rows(res)[ps.DEM_NAME]
    assert dem["status"] == "READ_BUDGET_EXCEEDED" and "DEM inspection budget" in dem["note"]
    cand = res.terrain_report["dem_candidates"][0]
    assert cand["name"] == ps.DEM_NAME and cand["decision"] == "REJECTED" and cand["first_failed"] == "read_budget"
    s = res.summary
    assert s["run_status"] == "PARTIAL_SUCCESS"
    assert s["statuses"]["unified"]["status"] == "PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE"
    assert s["statuses"]["dem"]["status"] == "RESOURCE_LIMIT" and ps.DEM_NAME in s["statuses"]["unified"]["reason"]
    stg = stages(res)
    assert stg["E"]["status"] == "BLOCKED" and "RESOURCE_LIMIT" in stg["E"]["reason"]
    assert stg["G"]["status"] == "BLOCKED" and "no validated DEM" in stg["G"]["reason"]
    assert all(x["status"] != "NOT_NEEDED" for x in stg.values())
    # the 2 collars without an RL say why they have none; nothing is invented
    ce = [c for c in res.terrain_report["collar_elevations"] if c["original_source"] != "SURVEY_MEASURED"]
    assert len(ce) == 2 and all(c["final_source"] == "NONE" and "no validated DEM" in c["reason"] for c in ce)


def test_collar_sampling_budget_keeps_the_dem_valid_for_terrain(tcfg):
    budgets = dict(config.system()["terrain"]["budgets"])
    tcfg(budgets={**budgets, "collar_sampling": {"mb": 0.2}})
    res = run(ps.connector(n_holes=12, rasters={}))
    dem = rows(res)[ps.DEM_NAME]
    assert dem["status"] == "OK" and dem["sampling"]["status"] == "READ_BUDGET_EXCEEDED"
    assert 0 < dem["sampling"]["collars_sampled"] < 12
    assert "terrain geometry" in dem["used_for"]  # the overview is read under its own budget
    assert res.terrain_report["budgets"]["collar_sampling"]["exhausted"] == "READ_BUDGET_EXCEEDED"


def test_exhausted_total_budget_is_reported_never_a_crash(tcfg):
    tcfg(max_read_mb=0.1)
    res = run(ps.connector(n_holes=12))
    assert res.ok and res.summary["run_status"] == "PARTIAL_SUCCESS"
    assert res.terrain_report["statuses"]["dem"]["status"] == "RESOURCE_LIMIT"
    assert rows(res)[ps.DEM_NAME]["status"] in ("READ_BUDGET_EXCEEDED", "TIME_LIMIT")


def _memory(monkeypatch, used_mb: float, limit_mb: float = 420.0) -> None:
    """The container memory the terrain plan sees (headroom = limit - used - GDAL cache - reserve)."""
    monkeypatch.setenv("NGM_TERRAIN_MEMORY_LIMIT_MB", str(limit_mb))
    monkeypatch.setattr("ngm3d.terrain.build.memory_mb", lambda: (used_mb, used_mb))


def test_tight_memory_coarsens_the_overview_instead_of_dropping_it(tcfg, monkeypatch):
    # CI run 48270068759: the overview asked for 2 x a full 400 x 400 grid (51 MB) and was skipped at ~313 MB in
    # use, while the real grid needed ~17 MB - the lightweight terrain must shrink to fit, never disappear
    tcfg(overview_cell_m=5.0, overview_max_cells=2000)  # a fine overview that cannot fit 30 MB of headroom
    _memory(monkeypatch, used_mb=334.0)  # headroom 420 - 334 - 32 - 24 = 30 MB
    res = run(ps.connector(n_holes=12, rasters={}))
    tr = res.terrain_report
    assert tr["status"] == "READY", tr["message"]
    ov = next(p for p in json.loads(gzip.decompress(res.terrain_gz))["patches"] if p.get("overview"))
    assert ov["cell"] > 5.0 and ov["nx"] * ov["ny"] * 160 <= 30 * 1048576
    assert any("coarsened" in h and "memory" in h for h in tr["hints"])
    assert res.summary["statuses"]["unified"]["status"] == "MODEL_READY_WITH_TERRAIN"


def test_no_memory_headroom_is_a_resource_limit_and_collars_are_still_sampled(tcfg, monkeypatch):
    _memory(monkeypatch, used_mb=360.0)  # headroom 4 MB < terrain.memory_min_headroom_mb
    res = run(ps.connector(n_holes=12, rasters={}))
    tr, s = res.terrain_report, res.summary
    assert res.ok and tr["status"] == "RESOURCE_LIMIT" and "360.0 MB in use" in tr["message"]
    cand = tr["dem_candidates"][0]
    assert cand["name"] == ps.DEM_NAME and cand["first_failed"] == "terrain_read"
    assert "MEMORY_LIMIT" in next(c for c in cand["checks"] if c["check"] == "terrain_read")["detail"]
    assert s["run_status"] == "PARTIAL_SUCCESS" and "360.0 MB in use" in s["statuses"]["unified"]["reason"]
    e = stages(res)["E"]  # a valid DEM whose terrain could not be read: the memory stop, never NOT_NEEDED
    assert e["status"] == "RESOURCE_LIMIT" and "360.0 MB in use" in e["reason"]
    # collar elevations were sampled BEFORE the terrain grid: the 2 collars without an RL are recovered anyway
    assert s["collars_dem_derived"] == 2 and tr["statuses"]["collar_elevation"]["status"] == "RECOVERED"


# ----------------------------------------------------------------------------- coverage, CRS, vertical datum
def test_partial_coverage_fills_only_where_the_dem_has_values(tcfg):
    third = ps.CLUSTERS[2]  # the workload's holes without an RL (every 6th) all lie in the third area
    dem = ps.VirtualStripedDEM(footprints=[(third[0], third[1], 1000.0)])  # only that drill area was flown
    res = run(ps.connector(n_holes=18, dem=dem, rasters={}))
    ce = {c["hole"]: c for c in res.terrain_report["collar_elevations"]}
    holes = wl.holes(18)
    for i, (h, (e, n, z, *_r)) in enumerate(holes.items()):
        if i % 3 == 2:  # the flown area
            assert ce[h]["coverage"] == "VALID"
        else:
            assert ce[h]["coverage"] == "NODATA" and ce[h]["sampled_elevation"] is None
            if z is None:
                assert ce[h]["final_source"] == "NONE" and "NoData" in ce[h]["reason"]
    derived = [h for h, c in ce.items() if c["final_source"] == "DEM_DERIVED"]
    assert derived and all(list(holes).index(h) % 3 == 2 for h in derived)
    assert res.terrain_report["statuses"]["collar_elevation"]["status"] == "RECOVERED"  # all lie in the flown area


def test_incompatible_collar_crs_names_the_failed_check(tcfg):
    res = run(ps.connector(n_holes=12, rasters={}), mapping={"crs": {"epsg": 32648, "confirmed_by": "user"}})
    assert res.ok
    cand = res.terrain_report["dem_candidates"][0]
    assert cand["name"] == ps.DEM_NAME and cand["first_failed"] == "collar_coverage"
    assert res.terrain_report["statuses"]["dem"]["status"] == "OUTSIDE_COVERAGE"
    assert res.summary["run_status"] == "PARTIAL_SUCCESS"
    assert "collar_coverage" in res.terrain_report["message"]


def test_missing_vertical_datum_is_never_guessed(tcfg):
    """Only one collar with a measured RL inside the DEM and no stated datum on either side: the vertical datum
    cannot be verified - no DEM-derived elevation, and each collar says why."""
    holes = wl.holes(12)
    keep = next(h for h, v in holes.items() if v[2] is not None)
    con = ps.connector(n_holes=12, rasters={})
    proj = con.folders[wl.FOLDER_ID]
    from tests.fixtures.synthetic import xlsx
    collar = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    collar += [[h, e, n, (z if h == keep else None), az, dp, eoh] for h, (e, n, z, az, dp, eoh) in holes.items()]
    proj.files["01. Collar/Workload_Collar_2026.xlsx"] = xlsx({"Collar": collar})
    res = run(con)
    assert res.summary["collars_dem_derived"] == 0
    ce = [c for c in res.terrain_report["collar_elevations"] if c["hole"] != keep]
    assert ce and all(c["final_source"] == "NONE" and "vertical datum not verified" in c["reason"] for c in ce)
    assert res.terrain_report["statuses"]["collar_elevation"]["status"] == "NOT_RECOVERED"
    assert stages(res)["G"]["status"] == "FAILED"


def test_vertical_datum_evidence_is_reported_and_checked_against_measured_collars(tcfg):
    """A compound CRS (UTM 49N + Baltic 1977 height) is reported from the metadata next to what the name says;
    DEM elevations are used only after the measured collars agree with the DEM."""
    dem = ps.VirtualStripedDEM(vertical_epsg=5705)
    res = run(ps.connector(n_holes=12, dem=dem, rasters={}))
    row = rows(res)[ps.DEM_NAME]
    assert row["vertical_datum"] == "Baltic 1977 height" and row["alignment"] in ("SAME_CRS", "REPROJECTED")
    cand = res.terrain_report["dem_candidates"][0]
    assert cand["vertical"]["metadata"] == "Baltic 1977 height" and cand["vertical"]["name"]
    assert cand["vertical"]["status"] == "CONSISTENT_WITH_MEASURED_COLLARS"
    assert res.terrain_report["statuses"]["dem"]["status"] == "LOADED" and res.summary["collars_dem_derived"] == 2


def test_a_dem_offset_from_the_measured_collars_is_never_used_for_elevations(tcfg):
    dem = ps.VirtualStripedDEM(offset_m=40.0)  # e.g. another vertical datum: 40 m from every measured collar
    res = run(ps.connector(n_holes=12, dem=dem, rasters={}))
    assert res.summary["collars_dem_derived"] == 0
    assert res.terrain_report["dem_candidates"][0]["vertical"]["status"] == "CONSTANT_OFFSET"
    ce = [c for c in res.terrain_report["collar_elevations"] if c["original_source"] != "SURVEY_MEASURED"]
    assert ce and all("CONSTANT_OFFSET" in c["reason"] and c["final_elevation"] is None for c in ce)


# ----------------------------------------------------------------------------- unsupported layout / format
def test_a_dem_in_an_unsupported_format_names_its_conversion(tcfg):
    con = ps.connector(n_holes=12, rasters={})
    repo = con.folders[wl.REPO_ID]
    repo.files.pop(ps.DEM_NAME)
    repo.files[ps.DEM_NAME.replace(".tif", ".ecw")] = ps.NeverRead(900_000_000)
    res = run(con)
    cand = res.terrain_report["dem_candidates"][0]
    assert cand["first_failed"] == "format" and cand["bytes_read_mb"] == 0
    row = rows(res)[ps.DEM_NAME.replace(".tif", ".ecw")]
    assert row["conversion"]["code"] == "DEM_CONVERSION_REQUIRED" and "-of COG" in row["conversion"]["command"]
    assert res.terrain_report["statuses"]["dem"]["status"] == "UNSUPPORTED"
    assert res.summary["run_status"] == "PARTIAL_SUCCESS"


def test_the_detailed_area_and_its_orthophoto_load_on_selection(tcfg):
    """Generate: the coarse DEM surface only; selecting an area reads its detail (the same model reused)."""
    tcfg(cluster_distance_m=1000)  # the three drill areas (2.5 km apart) are separate terrain groups
    res = run(ps.connector(n_holes=12), retain=True)
    assert [p.get("overview") for p in json.loads(gzip.decompress(res.terrain_gz))["patches"]] == [True]
    area = next(a for g in res.terrain_report["groups"] for a in g.get("areas") or [])
    res2 = terrain_update(ps.connector(n_holes=12), res.retained, area=area, model=res)
    assert res2.ok and res2.payload_gz is res.payload_gz  # the drillhole model is not rebuilt
    patches = json.loads(gzip.decompress(res2.terrain_gz))["patches"]
    detail = [p for p in patches if not p.get("overview")]
    assert len(detail) == 1 and not detail[0]["flat"] and detail[0]["cell"] < 20
    assert detail[0]["dem"] == [ps.DEM_NAME]
    assert res2.terrain_report["statuses"]["dem"]["status"] == "LOADED"
