"""v5.0 terrain from the actual project rasters: automatic DEM choice from verified metadata (with the reasons
shown in the audit), an optimised copy prepared once is used instead of its original, DEM-derived collar
elevations without mixing vertical references, unsupported ECW orthophotos never block the model, and project
name aliases (SYNTHETIC rasters generated in memory; nothing is written)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("rasterio")

from ngm3d.terrain.repository import name_match, project_names  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_dem_repository import DEM, connector, rasters, run  # noqa: E402
from tests.test_terrain_audit import DRONE, geotiff, rgb, surface  # noqa: E402


@pytest.fixture
def repo_env(monkeypatch):
    from tests.test_dem_repository import REPO_URL
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)


def _mostly_nodata() -> bytes:
    z = surface()
    z[10:, :] = -9999.0  # valid only along the northern edge: no collar gets a valid elevation from it
    return geotiff(z, nodata=-9999.0)


def test_dem_is_selected_automatically_from_verified_coverage(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m.tif": DEM, "Fixture_Alpha_North_DEM_5m.tif": _mostly_nodata()})
    res = run(con)
    st = rasters(res)
    assert res.summary["terrain_status"] == "READY"
    assert res.summary["terrain_dem_used"] == ["Fixture_Alpha_DEM_5m.tif"]
    assert st["Fixture_Alpha_North_DEM_5m.tif"]["status"] == "NOT_SELECTED_AUTO"
    assert not res.terrain_report["dem_choices"]  # nothing left for the user to decide
    assert any("selected automatically" in h for h in res.terrain_report["hints"])
    sel = {x["name"]: x for x in res.terrain_report["selection"]}
    codes = [w["code"] for w in sel["Fixture_Alpha_DEM_5m.tif"]["reasons"]]
    for c in ("PROJECT_NAME_MATCH", "CONTENT_DEM", "CRS", "COLLARS_INSIDE", "RESOLUTION", "LAYOUT"):
        assert c in codes, c
    assert "terrain geometry" in sel["Fixture_Alpha_DEM_5m.tif"]["used_for"]


def test_true_tie_is_still_left_to_the_user(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m.tif": DEM, "Fixture_Alpha_North_DEM_5m.tif": DEM})
    res = run(con)
    assert {r["status"] for r in rasters(res).values()} == {"AMBIGUOUS_PROJECT_MATCH"}  # same evidence: no guess


def test_optimised_copy_is_used_instead_of_its_original(repo_env):
    original = geotiff(surface(), nodata=-9999.0, overviews=False)  # tiled, no overviews: limited range reads
    cog = geotiff(surface(), nodata=-9999.0)  # tiled + overviews: the copy prepared once in Drive
    res = run(connector({"Fixture_Alpha_DEM_5m.tif": original, "Fixture_Alpha_DEM_5m_COG.tif": cog}))
    st = rasters(res)
    assert res.summary["terrain_dem_used"] == ["Fixture_Alpha_DEM_5m_COG.tif"]
    assert st["Fixture_Alpha_DEM_5m.tif"]["status"] == "SUPERSEDED_BY_OPTIMISED"
    assert "COG" in st["Fixture_Alpha_DEM_5m.tif"]["note"]


def _alpha_no_elevations() -> dict[str, bytes]:
    files = syn.alpha_files()
    collar = [["Coordinate system: WGS 84 / UTM zone 48N"], ["SYNTHETIC FIXTURE - not real data"], [],
              ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    collar += [[h, e, n, None, az, dp, eoh] for h, (e, n, _z, az, dp, eoh) in syn.ALPHA_HOLES.items()]
    files["FXA_COLLAR.xlsx"] = syn.xlsx({"Collar": collar})
    return files


def test_no_surveyed_collar_every_hole_from_the_dem_labelled_as_estimate(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m.tif": DEM}, project_files=_alpha_no_elevations())
    res = run(con)
    a = pd.DataFrame(res.audit).set_index("Hole_ID")
    placed = a[a["Collar_Easting_Found"].astype(bool)]
    assert len(placed) and set(placed["Elevation_Source"]) == {"DEM_DERIVED"}  # one vertical reference
    assert set(placed["DEM_Vertical_Status"]) == {"NO_SURVEYED_COLLARS"}
    assert res.summary["collars_dem_derived"] == len(placed)
    assert "not survey-grade" in (res.report_md or "")  # the validation report says it is an estimate


def test_mixed_measured_collars_still_need_the_vertical_check(repo_env):
    """With measured collars the DEM must agree with them first (v4.x rule kept): an offset DEM fills nothing."""
    con = connector({"Fixture_Alpha_DEM_5m.tif": geotiff(surface(offset=40.0), nodata=-9999.0)})
    res = run(con)
    a = pd.DataFrame(res.audit).set_index("Hole_ID")
    assert "DEM_DERIVED" not in set(a["Elevation_Source"].dropna())
    assert res.summary["collars_dem_derived"] == 0


def test_unsupported_ecw_orthophoto_never_blocks_the_model(repo_env):
    extra = {f"{DRONE}/Fixture_Alpha_Orthomosaic.ecw": b"ECW bytes this GDAL build cannot decode",
             f"{DRONE}/Fixture_Alpha_Orthomosaic_RGB.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}
    res = run(connector({"Fixture_Alpha_DEM_5m.tif": DEM}, project_extra=extra))
    st = rasters(res)
    ecw = st["Fixture_Alpha_Orthomosaic.ecw"]
    # v5.2: the approved COG equivalent (same name stem, RGB content checked) replaces the ECW - never opened
    assert ecw["status"] == "SUPERSEDED_BY_COG" and "Cloud Optimized GeoTIFF" in ecw["note"]
    assert ecw["bytes_read_mb"] == 0 and ecw["ecw"]["status"] == "ECW_DECODER_UNAVAILABLE"
    assert res.status == "MODEL_READY" and res.summary["terrain_status"] == "READY"
    rgb_row = st["Fixture_Alpha_Orthomosaic_RGB.tif"]
    assert rgb_row["status"] == "OK" and rgb_row["role"] == "ortho"
    assert rgb_row["equivalent_of"] == "Fixture_Alpha_Orthomosaic.ecw"
    # v5.2: draped on the overview at Generate (detail on area selection)
    assert res.terrain_report["statuses"]["ortho"]["status"] == "LOADED"
    assert "terrain texture" in rgb_row["used_for"]


def test_ecw_only_keeps_the_dem_surface_and_names_the_conversion(repo_env):
    extra = {f"{DRONE}/Fixture_Alpha_Orthomosaic.ecw": b"ECW bytes this GDAL build cannot decode"}
    res = run(connector({"Fixture_Alpha_DEM_5m.tif": DEM}, project_extra=extra))
    assert res.summary["terrain_status"] == "READY"  # the DEM surface without texture - no invented image
    assert not any("terrain texture" in (r.get("used_for") or []) for r in rasters(res).values())
    ecw = rasters(res)["Fixture_Alpha_Orthomosaic.ecw"]
    assert "Cloud Optimized GeoTIFF" in ecw["note"] and ecw["status"] == "ECW_DECODER_UNAVAILABLE"
    assert ecw["conversion"]["code"] == "ORTHOPHOTO_CONVERSION_REQUIRED" and ecw["bytes_read_mb"] == 0
    o = res.terrain_report["statuses"]["ortho"]
    assert o["status"] == "ECW_DECODER_UNAVAILABLE" and o["conversion"] == "ORTHOPHOTO_CONVERSION_REQUIRED"
    assert res.terrain_report["statuses"]["dem"]["status"] == "LOADED"  # the ECW never blocks the DEM
    # v5.2: the DEM terrain is ready, the orthophoto is not: stated as such, never COMPLETE_SUCCESS
    s = res.summary
    assert s["run_status"] == "PARTIAL_SUCCESS"
    assert s["run_label"] == "PARTIAL_SUCCESS — TERRAIN_READY, ORTHOPHOTO_UNAVAILABLE"
    assert s["statuses"]["unified"]["texture"] == "ELEVATION_COLOURS"
    assert res.terrain_report["ecw"]["status"] == "ECW_DECODER_UNAVAILABLE"
    stg = {x["key"]: x for x in res.run_stages["stages"]}
    assert stg["ortho"]["state"] == "BLOCKED" and "ECW_DECODER_UNAVAILABLE" in stg["ortho"]["reason"]
    assert stg["dem"]["state"] == "COMPLETED" and stg["pxrf"]["state"] == "COMPLETED"
    assert stg["validation"]["state"] == "PARTIAL"


def test_thematic_rasters_are_never_used_as_orthophoto(repo_env):
    extra = {f"{DRONE}/Fixture_Alpha_FeOx_RGB.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}
    res = run(connector({"Fixture_Alpha_DEM_5m.tif": DEM}, project_extra=extra))
    row = rasters(res)["Fixture_Alpha_FeOx_RGB.tif"]
    assert row["status"] == "DERIVED_PRODUCT" and not row.get("used_for")


@pytest.mark.parametrize("folder,raster", [
    ("Fixture Alpha", "FixtureAlpha_UAVLiDAR_DEM_0p5m_EPSG32648_Baltic77.tif"),
    ("Fixture_Alpha 2026", "Fixture Alpha DEM.tif"),
    ("Фикстур Альфа", "Fikstur_Alfa_UAVLiDAR_DEM.tif"),  # Mongolian / Russian Cyrillic folder, Latin raster
])
def test_project_name_variants_match(folder, raster):
    assert name_match(raster, project_names(folder, [], [])) is not None


def test_mongolian_vowel_variants_match_by_name():
    """ө / ү romanised as o, u or ö / ü (made-up "Төгүр" ~ "Tugur" ~ "Togor"): an exact key or a similar name
    (a similar name is used only after the collars are verified inside the raster)."""
    from ngm3d.terrain.repository import similar_match
    projects = project_names("Фикстур Төгүр", [], [])
    assert name_match("FiksturTugur_DEM.tif", projects) is not None
    assert similar_match("Fikstur_Togor_DEM.tif", projects) is not None


def test_env_aliases_link_differently_named_folders(monkeypatch):
    from ngm3d.terrain.repository import project_aliases
    monkeypatch.setenv("NGM_PROJECT_ALIASES", "Fixture Alpha = FXA Block | Альфа Талбай; Fixture Beta = FXB")
    groups = project_aliases()
    assert len(groups) == 2
    projects = project_names("FXA Block 2026", [], [])
    assert name_match("Fixture_Alpha_DEM_5m.tif", projects) is not None  # via the deployment's alias list
    monkeypatch.delenv("NGM_PROJECT_ALIASES")
    assert name_match("Fixture_Alpha_DEM_5m.tif", project_names("FXA Block 2026", [], [])) is None
    assert np.isfinite(1.0)


# ----------------------------------------------------------------------------- v5.0 early CRS evidence
def _workload(monkeypatch, n_holes=6):
    from tests.fixtures import workload as wl
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", wl.REPO_URL)
    return wl, wl.connector(wl.dem_bytes(300), n_holes=n_holes, rasters=wl.raster_files(ecw=False))


def test_early_dem_footprint_offers_the_crs_without_applying_it(monkeypatch):
    """Collar table without a CRS: before pXRF is read, the DEM headers (CRS + bounds only) say inside which
    DEM the collars fall - offered with the one CRS question, never applied without the user."""
    from ngm3d.engine import ProcessRequest, process
    wl, con = _workload(monkeypatch)
    seen: dict = {}
    res = process(con, ProcessRequest(source_url=wl.URL), on_early=seen.update)
    assert seen["needs_crs_confirmation"]
    fp = {f["raster"]: f for f in seen["dem_footprints"]}
    assert fp[wl.DEM_NAME]["status"] == "CHECKED" and fp[wl.DEM_NAME]["epsg"] == wl.EPSG
    assert fp[wl.DEM_NAME]["collars_inside"] == 6
    top = seen["crs_candidates"][0]
    assert top["epsg"] == wl.EPSG and top["collars_inside"] == 6 and top["collars_total"] == 6
    assert wl.DEM_NAME in top["rasters"] and "not evidence" in top["basis"]
    assert res.geo_context["crs"]["status"] == "UNKNOWN" and not res.geo_context["crs"].get("epsg")  # never applied


def test_early_dem_footprint_is_skipped_when_the_crs_is_stated(monkeypatch):
    """A stated (or confirmed) collar CRS needs no evidence: no header is read for the question."""
    from ngm3d.engine import ProcessRequest, process
    wl, con = _workload(monkeypatch)
    seen: dict = {}
    req = ProcessRequest(source_url=wl.URL, mapping={"crs": {"epsg": wl.EPSG, "confirmed_by": "test"}})
    process(con, req, on_early=seen.update)
    assert not seen["needs_crs_confirmation"] and seen["dem_footprints"] == [] and seen["crs_candidates"] == []


def test_early_dem_footprint_is_off_without_raster_terrain(monkeypatch):
    from ngm3d.engine import ProcessRequest, process
    wl, con = _workload(monkeypatch)
    monkeypatch.setenv("NGM_RASTER_TERRAIN", "0")
    seen: dict = {}
    process(con, ProcessRequest(source_url=wl.URL), on_early=seen.update)
    assert seen["dem_footprints"] == [] and seen["crs_candidates"] == []


# ----------------------------------------------------------------------------- v5.0 striped per-area windows
def _striped_run(monkeypatch, **terrain_cfg):
    """The workload with a STRIPED DEM without overviews (a plain LiDAR export) and a stated CRS."""
    from ngm3d import config
    from ngm3d.engine import ProcessRequest, process
    from tests.fixtures import workload as wl
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", wl.REPO_URL)
    cached = config._load("system", str(config.config_dir()))["terrain"]  # system() returns copies
    for k, v in terrain_cfg.items():
        monkeypatch.setitem(cached, k, v)
    con = wl.connector(wl.dem_bytes(3000, tiled=False, overviews=False), n_holes=6,
                       rasters=wl.raster_files(ortho=False, ecw=False))
    res = process(con, ProcessRequest(source_url=wl.URL, mapping={"crs": {"epsg": wl.EPSG, "confirmed_by": "t"}}))
    rep = res.terrain_report
    dem = next(r for r in rep["rasters"] if r["name"] == wl.DEM_NAME)
    return rep, dem


def test_striped_area_window_is_row_sampled_even_when_it_fits_the_budget(monkeypatch):
    """A per-area window of a striped DEM can fit the read budget on paper and still transfer hundreds of MB
    (the 1.3 GB benchmark: 245 MB estimated, 314 MB fetched, budget exhausted midway -> flat terrain).
    Above `striped_full_read_max_mb` it is row-sampled; below it the full (averaged) read is kept."""
    # a small test raster: 4 KB ranges keep row sampling worthwhile (12 KB strips)
    rep, dem = _striped_run(monkeypatch, striped_full_read_max_mb=1, row_sample_chunk_kb=4)
    assert rep["status"] == "READY" and "terrain geometry" in dem["used_for"]
    assert (dem.get("read_mode") or {}).get("mode") == "ROW_SAMPLED"
    rep, dem = _striped_run(monkeypatch, striped_full_read_max_mb=100000)
    assert rep["status"] == "READY" and "terrain geometry" in dem["used_for"] and not dem.get("read_mode")


def test_a_budget_hit_inside_a_gdal_read_is_reported_by_its_code(monkeypatch):
    """A read limit raised inside GDAL surfaces as RasterioIOError: the report names the limit, not 'read
    failed (RasterioIOError)'."""
    # inspection reads ~12.5 MB, the full DEM window ~9 MB: a 16 MB budget runs out inside the GDAL read
    rep, dem = _striped_run(monkeypatch, striped_full_read_max_mb=100000, read_estimate_margin=0.001,
                            max_read_mb=16)
    notes = [n for p in rep.get("patches") or [] for n in p.get("notes") or []] + [dem.get("note") or ""]
    text = " ".join(notes)
    assert "RasterioIOError" not in text and "READ_BUDGET_EXCEEDED" in text, notes
