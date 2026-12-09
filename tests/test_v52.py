"""v5.2: the processing coordinator (eight stages as the backend runs them), ECW capability without claims,
COG equivalents, assay-bar data and scale (SYNTHETIC data only; mocked ECW is never reported as verified)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from ngm3d.coordinator import FINAL, STAGES8, STEP_STAGE, RunStages, outcome_state
from ngm3d.engine import STAGES

REPO = Path(__file__).resolve().parents[1]
STATIC = REPO / "src" / "ngm3d" / "dashboard" / "static"


# ------------------------------------------------------------------ coordinator
def test_every_engine_step_belongs_to_exactly_one_stage():
    assert set(STAGES) <= set(STEP_STAGE)
    assert set(STEP_STAGE.values()) == set(STAGES8)
    assert STAGES8 == ("discovery", "collars", "dem", "ortho", "geometry", "pxrf", "unified", "validation")


def test_stage_transitions_follow_the_engine_steps():
    rs = RunStages()
    snap = rs.snapshot()
    assert [x["state"] for x in snap["stages"]] == ["PENDING"] * 8 and not snap["finished"]
    rs.step("validate_url")
    rs.step("discover_drillholes", "12 folders")
    assert rs.state("discovery") == "RUNNING"
    rs.step("read_collars")  # the next stage starts: discovery ends (it was not marked otherwise)
    assert rs.state("discovery") == "COMPLETED" and rs.state("collars") == "RUNNING"
    rs.done("collars", "PARTIAL", "collar CRS unknown", collars=3)
    rs.wait("dem", "waiting for the collar coordinate system")
    rs.step("build_geometry")
    snap = rs.snapshot()
    st = {x["key"]: x for x in snap["stages"]}
    assert st["collars"]["state"] == "PARTIAL" and st["collars"]["reason"] == "collar CRS unknown"
    assert st["collars"]["info"] == {"collars": 3}
    assert st["dem"]["state"] == "PENDING" and "coordinate system" in st["dem"]["reason"]
    assert st["geometry"]["state"] == "RUNNING" and snap["current"] == "geometry"
    assert st["discovery"]["order"] == 1 and st["collars"]["order"] == 2 and st["geometry"]["order"] == 3
    assert not snap["finished"]  # never a final state while anything is pending or running


def test_dem_and_orthophoto_run_together_and_are_shown_as_concurrent():
    rs = RunStages()
    rs.hold("dem", "ortho")
    rs.step("terrain_dem", "overview")
    rs.step("terrain_ortho")  # a held stage is not ended by another step
    snap = rs.snapshot()
    assert sorted(snap["concurrent"]) == ["dem", "ortho"]
    rs.done("dem", "COMPLETED")
    rs.done("ortho", "BLOCKED", "ECW_DECODER_UNAVAILABLE: conversion to COG required")
    snap = rs.snapshot()
    assert snap["concurrent"] == [] and {x["key"]: x["state"] for x in snap["stages"]}["ortho"] == "BLOCKED"


def test_a_stage_that_runs_again_keeps_its_last_outcome_until_marked():
    rs = RunStages()
    rs.step("read_tables")
    rs.done("pxrf", "PARTIAL", "3 file(s) wait for the next batch")
    rs.next_batch()
    rs.step("read_tables")  # the automatic next batch
    assert rs.state("pxrf") == "RUNNING" and rs.snapshot()["batch"] == 2
    rs.step("build_model")  # ended without a new mark: the earlier outcome comes back
    st = {x["key"]: x for x in rs.snapshot()["stages"]}
    assert st["pxrf"]["state"] == "PARTIAL" and st["pxrf"]["runs"] == 2 and st["pxrf"]["batch"] == 2


def test_the_final_check_waits_for_a_follow_up_step():
    rs = RunStages()
    rs.step("validate_run")
    rs.step("read_tables")  # an automatic continuation after the first check
    assert rs.state("validation") == "PENDING"
    with pytest.raises(ValueError):
        rs.done("validation", "RUNNING")
    for k in STAGES8:
        rs.done(k, "COMPLETED" if k != "dem" else "SKIPPED", "" if k != "dem" else "NOT_FOUND: no DEM")
    assert rs.finished() and rs.snapshot()["finished"]


def test_snapshot_holds_counts_codes_and_durations_only():
    rs = RunStages(memory=lambda: {"used_mb": 120.5, "peak_mb": 160.0, "state": "OK", "token": "x"})
    rs.step("read_tables", "file 3 / 9")
    rs.files("pxrf", 3, 9)
    time.sleep(0.05)
    snap = rs.snapshot()
    st = {x["key"]: x for x in snap["stages"]}
    assert st["pxrf"]["files_done"] == 3 and st["pxrf"]["files_total"] == 9 and st["pxrf"]["seconds"] >= 0.0
    assert snap["memory"] == {"used_mb": 120.5, "peak_mb": 160.0, "state": "OK"}  # nothing else from the reading
    assert snap["elapsed_s"] >= 0.0 and snap["operation"] == "read_tables"
    json.dumps(snap)  # plain JSON for the progress API


def test_a_failing_memory_reading_never_breaks_the_progress_view():
    def boom():
        raise RuntimeError("cgroup unreadable")
    snap = RunStages(memory=boom).snapshot()
    assert "memory" not in snap and len(snap["stages"]) == 8


def test_failed_stage_is_listed_as_an_error():
    rs = RunStages()
    rs.step("terrain_dem")
    rs.done("dem", "FAILED", "MEMORY_LIMIT: the DEM window does not fit")
    snap = rs.snapshot()
    assert snap["errors"] == [{"stage": "dem", "reason": "MEMORY_LIMIT: the DEM window does not fit"}]


@pytest.mark.parametrize("run_status,state", [("COMPLETE_SUCCESS", "COMPLETED"), ("PARTIAL_SUCCESS", "PARTIAL"),
                                              ("PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE", "PARTIAL"),
                                              ("FAILED", "FAILED"), (None, "FAILED")])
def test_validation_state_follows_the_run_status(run_status, state):
    assert outcome_state(run_status) == state and state in FINAL


# ------------------------------------------------------------------ the stage view refreshes with the final model
def test_collar_and_geometry_stages_reflect_a_crs_confirmed_during_the_run():
    pytest.importorskip("rasterio")
    from ngm3d.engine import process
    from tests.test_progressive import CRS, RASTERS, alpha_no_crs, req

    flag = {"confirmed": False}
    tracker = RunStages()
    shown = {}

    def on_model(res):
        shown.update({x["key"]: x for x in tracker.snapshot()["stages"]})
        flag["confirmed"] = True
    res = process(alpha_no_crs(RASTERS), req(), on_model=on_model, crs_provider=lambda: CRS if flag["confirmed"] else None,
                  stages=tracker)
    # while the drillholes were shown, the collar stage said what it waited for
    assert shown["collars"]["state"] == "PARTIAL" and "coordinate system" in shown["collars"]["reason"]
    assert shown["geometry"]["state"] == "PARTIAL"
    st = {x["key"]: x for x in res.run_stages["stages"]}
    assert st["collars"]["state"] == "COMPLETED" and st["collars"]["info"]["crs_confirmed_during_run"] is True
    # the DEM gave the missing collar elevation: every hole is in absolute 3D, and the geometry stage says so
    assert res.summary["holes_absolute_3d"] == 6
    assert st["geometry"]["state"] == "COMPLETED" and st["geometry"]["info"]["holes_relative_only"] == 0
    # every stage but the final check (the coordinating job marks that one) has ended
    assert all(x["state"] in FINAL for k, x in st.items() if k != "validation")


# ------------------------------------------------------------------ ECW capability (no claim without decoding)
def test_ecw_without_a_driver_is_decoder_unavailable(monkeypatch):
    from ngm3d.terrain import capability as cap

    monkeypatch.delenv("NGM_ECW_SERVER_LICENCE", raising=False)
    e = cap._ecw(False)
    assert e["status"] == "ECW_DECODER_UNAVAILABLE" and e["decode_verified"] is False and e["access_modes"] == []


def test_a_registered_driver_name_alone_is_never_reported_as_support(monkeypatch):
    from ngm3d.terrain import capability as cap

    monkeypatch.setenv("NGM_ECW_SERVER_LICENCE", "declared")
    monkeypatch.delenv("NGM_ECW_VERIFY_SAMPLE", raising=False)
    e = cap._ecw(True)  # a mocked registration: the driver NAME is there, nothing was decoded
    assert e["driver_registered"] is True and e["decode_verified"] is False
    assert e["status"] == "ECW_DECODER_UNAVAILABLE" and "not verified" in e["verify_detail"]


def test_an_unreadable_verification_sample_is_not_verified(monkeypatch, tmp_path):
    pytest.importorskip("rasterio")
    from ngm3d.terrain import capability as cap

    fake = tmp_path / "sample.ecw"
    fake.write_bytes(b"not an ECW file")
    monkeypatch.setenv("NGM_ECW_VERIFY_SAMPLE", str(fake))
    monkeypatch.setenv("NGM_ECW_SERVER_LICENCE", "declared")
    e = cap._ecw(True)
    assert e["decode_verified"] is False and e["status"] == "ECW_DECODER_UNAVAILABLE"
    assert "failed" in e["verify_detail"] or "did not decode" in e["verify_detail"]


def test_licence_is_required_after_verified_decoding(monkeypatch):
    """Simulated verified decoding (a test double for the SDK read) - the status names the missing licence and a
    double is never used outside this test."""
    from ngm3d.terrain import capability as cap

    monkeypatch.delenv("NGM_ECW_SERVER_LICENCE", raising=False)
    monkeypatch.setenv("NGM_ECW_VERIFY_SAMPLE", "sample.ecw")

    class _DS:
        driver, count, width, height = "ECW", 3, 16, 16

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, window=None):
            import numpy as np
            return np.ones((3, 16, 16), dtype="uint8")
    rasterio = pytest.importorskip("rasterio")
    monkeypatch.setattr(rasterio, "open", lambda *a, **k: _DS())
    e = cap._ecw(True)
    assert e["decode_verified"] is True and e["status"] == "ECW_LICENCE_REQUIRED" and e["access_modes"] == []
    monkeypatch.setenv("NGM_ECW_SERVER_LICENCE", "declared")
    e = cap._ecw(True)
    assert e["status"] == "ECW_NATIVE_AVAILABLE" and e["licence"] == "DECLARED_BY_OPERATOR"


def test_healthz_probe_reports_the_ecw_block():
    pytest.importorskip("rasterio")
    from ngm3d.terrain import capability as cap

    e = cap.ecw_capability()
    assert set(e) >= {"driver_registered", "decode_verified", "licence", "access_modes", "status", "cache_max_mb"}
    assert e["status"] in cap.ECW_STATUSES
    assert not (e["status"] == "ECW_NATIVE_AVAILABLE" and not e["decode_verified"])


# ------------------------------------------------------------------ COG equivalent of an ECW
@pytest.mark.parametrize("ecw,cog,same", [
    ("Site_Orthophoto.ecw", "Site_Orthophoto_RGB_COG.tif", True),
    ("Site_Orthomosaic.ecw", "Site_Orthomosaic_RGB.tif", True),
    ("Area1_ortho_5cm.ecw", "Area1_ortho_COG.tif", True),
    ("Site_Orthophoto.ecw", "Other_Site_Orthophoto_COG.tif", False),
    ("Site_Orthophoto.ecw", "Site_Geology_Map.tif", False),
])
def test_cog_equivalent_matching(ecw, cog, same):
    from ngm3d.terrain.build import _cog_key

    assert (_cog_key(ecw) == _cog_key(cog)) is same


def test_ecw_is_superseded_only_by_an_efficient_rgb_cog():
    from ngm3d.terrain.build import _prefer_cog_equivalent

    rows = [{"name": "Site_Orthophoto.ecw", "status": "ECW_DECODER_UNAVAILABLE", "role": "ortho"},
            {"name": "Site_Orthophoto_RGB_COG.tif", "status": "OK", "role": "ortho", "layout": {"range_reads": "efficient"}}]
    _prefer_cog_equivalent(rows)
    assert rows[0]["status"] == "SUPERSEDED_BY_COG" and rows[1]["equivalent_of"] == "Site_Orthophoto.ecw"
    assert "not converted" in rows[0]["note"] and "approved" not in rows[0]["note"]
    striped = [{"name": "Site_Orthophoto.ecw", "status": "ECW_DECODER_UNAVAILABLE", "role": "ortho"},
               {"name": "Site_Orthophoto_RGB.tif", "status": "OK", "role": "ortho", "layout": {"range_reads": "slow"}},
               {"name": "Site_Orthophoto_map.tif", "status": "OK", "role": "map", "layout": {"range_reads": "efficient"}}]
    _prefer_cog_equivalent(striped)
    assert striped[0]["status"] == "ECW_DECODER_UNAVAILABLE"  # no efficient RGB equivalent: still needs conversion


# ------------------------------------------------------------------ assay-bar data in the model payload
def test_payload_has_every_elements_values_and_original_units(alpha_result):
    from ngm3d.visualization import decode_payload

    p = decode_payload(alpha_result.payload_gz)
    n = len(p["readings"]["hole"])
    assert {e["id"] for e in p["elements"]} == set(p["values"])  # an element switch needs no request
    for e in p["elements"]:
        assert e["units"] and len(e["unit_factors"]) == len(e["units"])
        if len(e["units"]) > 1:
            assert len(p["units"][e["id"]]) == n
    # below-LOD readings have no value (never 0) and are listed separately
    for el, lod in p["lod"].items():
        assert all(p["values"][el][i] is None for i in lod)
    for k in ("from", "to", "src", "sheet", "row", "inst", "method", "status"):
        assert len(p["readings"][k]) == n  # every hover field travels with the reading


def test_element_and_bar_settings_never_request_data():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    for ctl in ("cElement", "bSide", "bAz", "bAxis", "bColour", "bVmax", "bLen", "bThick", "bShared", "bAnom",
                "bBase", "aMode", "aHole", "aAz"):
        m = re.search(r'\$\("' + ctl + r'"\)\.(?:onchange|oninput|addEventListener)[^\n]*', js)
        assert m, ctl
        assert not re.search(r"fetch\(|getJSON|getGzJSON|run\(", m.group(0)), ctl


def test_bars_are_batched_never_one_trace_per_bar():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    body = js[js.index("function bars3D("):js.index("function barReference(")]
    assert body.count("out.push(") == 2  # the bars and the anomaly tip markers - two traces for any number of bars
    sec = js[js.index("function renderAssay("):js.index("function selectReading(")]
    assert sec.count('type: "bar"') == 1


# ------------------------------------------------------------------ bar scale (Node, the page's own module)
NODE = shutil.which("node")
BARS_JS = r"""
const B = require(process.argv[1]);
const vals = [100, 1000, null, 10, 0, 5000, 50];
const hole = [0, 0, 0, 1, 1, 1, 1];
const lod = new Set([2]);
const out = {};
const lin = B.barScale([0, 1, 3, 4, 5, 6], vals, (i) => hole[i], {axis: "linear", vmax: null, shared: true});
out.lin = Object.fromEntries(lin.frac); out.lin_legend = lin.legend; out.lin_not = lin.notDrawn;
const log = B.barScale([0, 1, 3, 4, 5, 6], vals, (i) => hole[i], {axis: "log", vmax: null, shared: true});
out.log = Object.fromEntries(log.frac); out.log_legend = log.legend; out.log_not = log.notDrawn;
const per = B.barScale([0, 1, 3, 5], vals, (i) => hole[i], {axis: "linear", vmax: null, shared: false});
out.per = Object.fromEntries(per.frac); out.per_hole = per.perHole; out.per_legend = per.legend;
const man = B.barScale([0, 1, 5], vals, (i) => hole[i], {axis: "linear", vmax: 1000, shared: true});
out.man = Object.fromEntries(man.frac);
const miss = B.barScale([2], vals, (i) => hole[i], {axis: "linear", vmax: 10, shared: true});
out.miss = Object.fromEntries(miss.frac); out.miss_not = miss.notDrawn;
out.counts = B.barCounts([0, 1, 2, 3, 4, 5, 6], [100, 1000, null, 10, 0, null, 50], lod, null);
out.az_ns = B.sectionAzimuth([[500, 0], [500, 300], [501, 900]]);
out.az_ne = B.sectionAzimuth([[0, 0], [100, 100], [300, 300]]);
out.az_ew = B.sectionAzimuth([[0, 10], [400, 10]]);
out.az_one = B.sectionAzimuth([[0, 0]]);
out.az_same = B.sectionAzimuth([[5, 5], [5.2, 5.1]]);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def bars():
    if not NODE:
        pytest.skip("node is not installed")
    r = subprocess.run([NODE, "-e", BARS_JS, str(STATIC / "assay_bars.js")], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_linear_bars_are_proportional_to_the_concentration(bars):
    f = {int(k): v for k, v in bars["lin"].items()}
    assert f[5] == 1.0 and f[1] == pytest.approx(0.2) and f[0] == pytest.approx(0.02)
    assert f[4] == 0.0  # a measured 0 is a zero-length bar (it was measured)
    assert bars["lin_legend"] == {"lo": 0, "hi": 5000, "log": False} and bars["lin_not"] == 0


def test_log_bars_never_place_zero_and_keep_the_order(bars):
    f = {int(k): v for k, v in bars["log"].items()}
    assert 4 not in f and bars["log_not"] == 1  # 0 has no place on a log axis: counted, not drawn
    assert f[3] < f[6] < f[0] < f[1] < f[5] == pytest.approx(1.0) and f[3] > 0
    assert bars["log_legend"]["lo"] == 1 and bars["log_legend"]["hi"] == 5000


def test_common_and_per_hole_scales(bars):
    f = {int(k): v for k, v in bars["per"].items()}
    assert f[1] == 1.0 and f[5] == 1.0  # each hole's maximum is the full length
    assert bars["per_hole"] is True and bars["per_legend"] is None


def test_manual_scale_is_never_clipped(bars):
    f = {int(k): v for k, v in bars["man"].items()}
    assert f[1] == 1.0 and f[5] == pytest.approx(5.0)  # longer than the full length - not cut off


def test_missing_values_are_never_bars_and_lod_is_counted_separately(bars):
    assert bars["miss"] == {} and bars["miss_not"] == 1
    assert bars["counts"] == {"lod": 1, "missing": 1}


def test_multi_hole_section_plane_follows_the_collars(bars):
    assert bars["az_ns"] == pytest.approx(0.1, abs=0.2)  # a north-south line of collars
    assert bars["az_ne"] == pytest.approx(45.0)
    assert bars["az_ew"] == pytest.approx(90.0)
    assert bars["az_one"] is None and bars["az_same"] is None  # the chosen azimuth is used instead


# ------------------------------------------------------------------ orthophoto drape at Generate: real reason
@pytest.mark.parametrize("note,status", [
    ("MEMORY_LIMIT: not draped on the overview - 5 MB needed, 0 MB free (366 MB in use, limit 420 MB)", "MEMORY_LIMIT"),
    ("UNREADABLE: not draped on the overview - READ_BUDGET_EXCEEDED", "UNREADABLE"),
])
def test_an_overview_drape_stop_is_reported_with_its_reason_not_as_area_not_selected(note, status):
    from ngm3d.terrain.build import TerrainResult, terrain_statuses

    res = TerrainResult(status="READY", rasters=[
        {"name": "dem.tif", "role": "dem", "status": "OK", "used_for": ["terrain geometry"]},
        {"name": "ortho.tif", "role": "ortho", "status": "OK", "used_for": [], "note": note}],
        patches=[{"id": "OV", "overview": True}])
    o = terrain_statuses(res)["ortho"]
    assert o["status"] == status and o["file"] == "ortho.tif"
    assert note.split(" - ", 1)[1] in o["reason"] and "draped when an area is selected" in o["reason"]
    # once an area's detailed terrain carries the texture, the orthophoto is loaded
    res.rasters[1]["used_for"] = ["terrain texture"]
    res.patches.append({"id": "T1"})
    assert terrain_statuses(res)["ortho"]["status"] == "LOADED"


def test_without_a_stop_the_overview_only_orthophoto_waits_for_an_area():
    from ngm3d.terrain.build import TerrainResult, terrain_statuses

    res = TerrainResult(status="READY", rasters=[
        {"name": "dem.tif", "role": "dem", "status": "OK", "used_for": ["terrain geometry"]},
        {"name": "ortho.tif", "role": "ortho", "status": "OK", "used_for": []}],
        patches=[{"id": "OV", "overview": True}])
    assert terrain_statuses(res)["ortho"]["status"] == "AREA_NOT_SELECTED"
