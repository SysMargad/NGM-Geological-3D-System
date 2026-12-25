"""v4.6: central DEM repository, project matching, collar-CRS confirmation, large-raster layout,
geological maps and the per-hole depth completeness report.

All folders, names and rasters here are SYNTHETIC (generated in memory for these tests only)."""

from __future__ import annotations

import gzip
import json

import numpy as np
import pandas as pd
import pytest

rasterio = pytest.importorskip("rasterio")
from rasterio.io import MemoryFile  # noqa: E402
from rasterio.transform import from_origin  # noqa: E402

from ngm3d import config  # noqa: E402
from ngm3d.connectors import InMemoryConnector  # noqa: E402
from ngm3d.dashboard.demo import MultiFolderConnector  # noqa: E402
from ngm3d.engine import ProcessRequest, process, sanitize_mapping, terrain_update  # noqa: E402
from ngm3d.models import SourceFile  # noqa: E402
from ngm3d.normalization.crs import crs_lines, detect_crs  # noqa: E402
from ngm3d.terrain import build_terrain  # noqa: E402
from ngm3d.terrain.classify import is_geological_map, name_role  # noqa: E402
from ngm3d.terrain.repository import (compact, leading_key, name_claims, name_match, project_key,  # noqa: E402
                                      project_names, repository_urls)
from ngm3d.validation.completeness import depth_spacing  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_server import start  # noqa: E402,F401
from tests.test_terrain_audit import DRONE, H, RES, W, X0, Y1, _collars, _con, geotiff, rgb, surface  # noqa: E402

REPO_ID = "1FixtureDemRepository000000000"
REPO_URL = f"https://drive.google.com/drive/folders/{REPO_ID}"
DEM = geotiff(surface(), nodata=-9999.0)
FAR_DEM = geotiff(surface(), x0=X0 + 50000, nodata=-9999.0)


def sf(name: str, path: str = "") -> SourceFile:
    return SourceFile(file_id=f"id-{name}", name=name, path=path, mime_type="image/tiff", size=10)


def connector(repo_files: dict[str, bytes], project_extra: dict[str, bytes] | None = None,
              project_files: dict[str, bytes] | None = None) -> MultiFolderConnector:
    files = {**(project_files or syn.alpha_files()), **(project_extra or {})}
    alpha = InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, files)
    repo = InMemoryConnector(REPO_ID, "Central DEM Repository", repo_files)
    return MultiFolderConnector({syn.ALPHA_FOLDER_ID: alpha, REPO_ID: repo})


def run(con, **kw):
    return process(con, ProcessRequest(source_url=syn.ALPHA_URL), **kw)


def rasters(res) -> dict[str, dict]:
    return {r["name"]: r for r in res.terrain_report.get("rasters", [])}


@pytest.fixture
def repo_env(monkeypatch):
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)


# ----------------------------------------------------------------------------- names
def test_project_names_are_normalised_and_generic_words_ignored():
    assert compact("Fixture Alpha") == compact("fixture_alpha") == compact("FixtureAlpha") == "fixturealpha"
    assert compact("Фикстур Альфа") == "fiksturalfa"  # Cyrillic transliterated for comparison
    assert project_key("1. Geological Data Acquisition") == ""  # folder structure, not a project
    assert project_key("Fixture Alpha 2026") == "fixturealpha"
    assert leading_key("Fixture_Alpha_UAVLiDAR_DEM_0p5m_EPSG32648_Baltic77.tif") == "fixturealpha"
    assert leading_key("FixtureAlpha_DEM.tif") == "fixturealpha"
    projects = project_names("Fixture Alpha 2026", ["Exploration", "Fixture Alpha Project"], [])
    assert [p["key"] for p in projects] == ["fixturealpha"]  # one key, deduplicated
    for name in ("Fixture_Alpha_UAVLiDAR_DEM_0p5m_EPSG32648_Baltic77.tif", "FIXTURE-ALPHA dem.tif",
                 "fixturealpha_dtm.tiff"):
        assert name_match(name, projects) == "fixturealpha"
    for name in ("Fixture_Gamma_DEM.tif", "Alpha_DEM.tif", "Regional_SRTM_30m.tif"):
        assert name_match(name, projects) is None


def test_name_claims_are_parsed_for_verification_only():
    c = name_claims("Fixture_Alpha_UAVLiDAR_DEM_0p5m_EPSG32649_Baltic77.tif")
    assert c == {"epsg": 32649, "res_m": 0.5, "vertical": "baltic 77"}
    assert name_claims("dem.tif") == {}


def test_repository_links_come_from_deployment_configuration(monkeypatch):
    monkeypatch.delenv("NGM_DEM_REPOSITORY_URLS", raising=False)
    assert repository_urls() == []  # nothing in the public configuration
    assert config.system()["terrain"]["repositories"] == []
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", f"{REPO_URL}, {REPO_URL}x")
    assert repository_urls() == [REPO_URL, REPO_URL + "x"]


# ----------------------------------------------------------------------------- repository search (engine)
def test_matching_repository_dem_is_used_and_unrelated_dem_is_not(repo_env):
    con = connector({"Fixture Alpha/Fixture_Alpha_UAVLiDAR_DEM_5m_EPSG32648_Baltic77.tif": DEM,
                     "Fixture Gamma/Fixture_Gamma_UAVLiDAR_DEM_5m_EPSG32648.tif": DEM})
    res = run(con)
    s = res.summary
    assert res.status == "MODEL_READY" and s["terrain_status"] == "READY"
    assert s["terrain_dem_used"] == ["Fixture_Alpha_UAVLiDAR_DEM_5m_EPSG32648_Baltic77.tif"]
    st = rasters(res)
    assert "Fixture_Gamma_UAVLiDAR_DEM_5m_EPSG32648.tif" not in st  # same footprint, other project: never opened
    row = st["Fixture_Alpha_UAVLiDAR_DEM_5m_EPSG32648_Baltic77.tif"]
    assert row["source"].startswith("repository") and row["repository_match"] == "name"
    assert row["name_check"]["epsg"]["status"] == "MATCH" and row["name_check"]["res_m"]["status"] == "MATCH"
    assert row["name_check"]["vertical"]["status"] == "NOT_IN_METADATA"  # a name claim is not a verified datum
    rep = res.terrain_report["repository"]
    assert rep["repositories"][0]["status"] == "SEARCHED" and rep["repositories"][0]["not_matched"] == 1
    assert s["collars_dem_derived"] == 1  # elevation check passed against the measured collars
    a = pd.DataFrame(res.audit).set_index("Hole_ID")
    assert a.loc["FXDH2604", "Elevation_Source"] == "DEM_DERIVED"
    assert a.loc["FXDH2601", "Elevation_Source"] == "SURVEY_MEASURED"  # measured values kept


def test_name_claim_that_contradicts_the_metadata_is_reported(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m_EPSG32649.tif": DEM})  # name says zone 49, raster is zone 48
    row = rasters(run(con))["Fixture_Alpha_DEM_5m_EPSG32649.tif"]
    assert row["name_check"]["epsg"] == {"name": 32649, "metadata": 32648, "status": "MISMATCH"}


def test_spatial_fallback_needs_collars_inside_in_a_confirmed_crs(repo_env):
    con = connector({"Block_A/Survey_Block_DEM.tif": DEM, "Block_B/Other_Block_DEM.tif": FAR_DEM})
    res = run(con)
    st = rasters(res)
    near, far = st["Survey_Block_DEM.tif"], st["Other_Block_DEM.tif"]
    assert near["repository_match"] == "spatial" and "terrain geometry" in near["used_for"]
    assert far["alignment"] == "NO_OVERLAP" and not far.get("used_for")
    assert res.summary["terrain_status"] == "READY"


def test_confirmed_collar_epsg_orders_footprint_candidates(repo_env, monkeypatch):
    """v5.4.2: no name match (the project's parent folders unreadable to the reader) and more DEMs than footprint
    slots: the precheck ranks the smallest first; once the collar CRS is confirmed the search is repeated and the
    DEM whose name states that EPSG is checked first. It is used because the collars fall inside it, never
    because of the name; the other zones' DEMs are never used."""
    import ngm3d.terrain.repository as rp
    base = rp.tcfg()
    monkeypatch.setattr(rp, "tcfg", lambda: {**base, "repository_spatial_candidates": 2})
    small = geotiff(surface()[:20, :20], x0=X0 + 90000, nodata=-9999.0)
    near = "Survey_Block_UAVLiDAR_DEM_0p5m_EPSG32648_Baltic77.tif"
    others = [f"Other_Block_{c}_UAVLiDAR_DEM_20m_EPSG3264{z}_Baltic77.tif" for c, z in (("A", 6), ("B", 7), ("C", 6))]
    con = connector({near: DEM + b"\0" * 200000, **{n: small for n in others}})  # the project DEM is the largest
    res = run(con)
    st = rasters(res)
    assert st[near]["repository_match"] == "spatial" and "terrain geometry" in st[near]["used_for"]
    assert res.summary["terrain_status"] == "READY"
    opened = [n for n in others if n in st]
    assert len(opened) <= 1 and not any(st[n].get("used_for") for n in opened)  # 2 slots: the far DEM is not used
    rep = res.terrain_report["repository"]
    assert rep["crs_epsg"] == 32648 and rep["repositories"][0]["spatial_candidates"][0] == near
    # without a confirmed EPSG the order is unchanged (smaller files first): the name alone proves nothing
    scan = rp.scan_repositories(con, [], crs_epsg=None)
    assert scan.report["repositories"][0]["spatial_candidates"][0] != near


def test_unrelated_repository_dem_alone_is_never_used(repo_env):
    res = run(connector({"Fixture_Gamma_DEM.tif": FAR_DEM}))
    assert res.status == "MODEL_READY" and res.summary["terrain_status"] != "READY"
    assert not res.summary.get("terrain_dem_used") and res.summary["collars_dem_derived"] == 0


def test_inaccessible_repository_is_reported_not_treated_as_empty(monkeypatch):
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", "https://drive.google.com/drive/folders/1NotListedRepository0000000000")
    res = run(connector({}))
    assert res.status == "MODEL_READY"
    rep = res.terrain_report["repository"]["repositories"][0]
    assert rep["status"] == "NOT_ACCESSIBLE" and rep["code"] == "NOT_FOUND"
    hints = res.terrain_report["hints"]
    assert any("could not be read" in h for h in hints) and not any("No DEM in the central" in h for h in hints)


def test_ambiguous_project_match_waits_for_the_user_choice(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m.tif": DEM, "Fixture_Alpha_North_DEM_5m.tif": DEM})
    first = run(con, retain=True)
    st = rasters(first)
    assert {st[n]["status"] for n in st} == {"AMBIGUOUS_PROJECT_MATCH"}
    assert not first.summary.get("terrain_dem_used") and first.summary["collars_dem_derived"] == 0
    choices = first.terrain_report["dem_choices"]
    assert {c["name"] for c in choices} == {"Fixture_Alpha_DEM_5m.tif", "Fixture_Alpha_North_DEM_5m.tif"}
    pick = next(c for c in choices if c["name"] == "Fixture_Alpha_DEM_5m.tif")
    res = terrain_update(con, first.retained, dem=pick["file_id"])
    assert res.summary["terrain_status"] == "READY"
    assert res.summary["terrain_dem_used"] == ["Fixture_Alpha_DEM_5m.tif"]
    assert rasters(res)["Fixture_Alpha_North_DEM_5m.tif"]["status"] == "NOT_SELECTED_BY_USER"


# ----------------------------------------------------------------------------- collar CRS
def _alpha_without_crs(statement: str | None) -> dict[str, bytes]:
    files = syn.alpha_files()
    collar = ([[statement]] if statement else []) + [["SYNTHETIC FIXTURE - not real data"], [],
                                                     ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    collar += [[h, *v] for h, v in syn.ALPHA_HOLES.items()]
    files["FXA_COLLAR.xlsx"] = syn.xlsx({"Collar": collar})
    return files


def test_unknown_collar_crs_is_suggested_never_applied_then_confirmed(repo_env):
    con = connector({"Fixture_Alpha_DEM_5m_EPSG32648.tif": DEM}, project_files=_alpha_without_crs("Grid: UTM zone 48"))
    first = run(con, retain=True)
    rep = first.terrain_report
    assert rep["collar_crs"]["epsg"] is None and first.summary["collars_dem_derived"] == 0
    assert first.summary["terrain_status"] == "NOT_ALIGNED"
    sug = {x["epsg"]: x for x in rep["crs_suggestions"]}
    assert sug[32648]["collars_inside"] >= 5 and sug[32648]["consistent_with_source_text"] is True
    crs = sanitize_mapping({"crs": {"epsg": 32648}}, "tester@example.org")["crs"]
    res = terrain_update(con, first.retained, crs=crs)
    assert res.terrain_report["collar_crs"]["status"] == "CONFIRMED_BY_USER"
    assert res.summary["terrain_status"] == "READY" and res.summary["collars_dem_derived"] == 1


def test_crs_text_in_headers_notes_and_names():
    assert detect_crs(["X (UTM48N)", "WGS84"])["epsg"] == 32648
    assert detect_crs(["Fixture_DEM_EPSG32648.tif"])["epsg"] == 32648
    assert detect_crs(["UTM zone 48"])["status"] == "PARTIAL"
    lines = crs_lines([["Notes"], ["Coordinate system: WGS 84 / UTM zone 48N"], ["Driller: fixture"]])
    assert lines == ["Coordinate system: WGS 84 / UTM zone 48N"]


# ----------------------------------------------------------------------------- large rasters
def test_striped_large_raster_gets_a_cog_hint(monkeypatch):
    small = {**config.system()["terrain"], "cog_hint_mb": 0.01}
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: small)
    with MemoryFile() as mf:
        with mf.open(driver="GTiff", width=W, height=H, count=1, dtype="float32", crs="EPSG:32648",
                     transform=from_origin(X0, Y1, RES, RES)) as ds:  # striped, no overviews
            ds.write(surface()[None])
        striped = mf.read()
    con, files = _con({"dem.tif": striped, "tiled.tif": DEM})
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    st = {x["name"]: x for x in r.rasters}
    assert st["dem.tif"]["layout"]["kind"] == "STRIPED" and st["dem.tif"]["layout"]["cog_required"]
    assert "gdal_translate -of COG" in st["dem.tif"]["layout"]["cog_hint"]
    assert st["tiled.tif"]["layout"]["kind"] == "COG_OR_TILED_WITH_OVERVIEWS" and "cog_hint" not in st["tiled.tif"]["layout"]


def test_area_cell_is_never_finer_than_the_dem_and_overview_is_coarse():
    con, files = _con({"dem.tif": DEM})
    # v5.1: the detailed area terrain is read when the area is selected (Generate reads the overview only)
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648},
                      area_holes=set(_collars()["Hole_ID"]))
    area = [p for p in r.patches if not p.get("overview")]
    assert area and all(p["cell"] >= RES - 1e-9 for p in area)
    for p in r.patches:
        if p.get("overview"):
            assert p["cell"] >= 20 and p["rgb"] is None


# ----------------------------------------------------------------------------- geological maps
def test_geological_map_is_never_an_orthophoto():
    assert is_geological_map(sf("Fixture_geological_map.tif"))
    assert is_geological_map(sf("map.tif", "Maps/Geology map"))
    assert not is_geological_map(sf("orthomosaic.tif", "1. Geological Data Acquisition/6. Drone"))
    assert name_role(sf("orthomosaic.tif", "1. Geological Data Acquisition/6. Drone"))[0] == "ortho"
    files = {f"{DRONE}/dem.tif": DEM, f"{DRONE}/interpreted_geology.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}
    alpha = InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, {**syn.alpha_files(), **files})
    res = run(alpha)
    st = rasters(res)
    assert not st["interpreted_geology.tif"].get("used_for")
    assert res.summary["terrain_texture_used"] == [] and res.summary["terrain_dem_used"] == ["dem.tif"]


# ----------------------------------------------------------------------------- depth completeness
def test_spacing_gap_that_is_a_whole_multiple_is_a_candidate_missing_depth():
    d = depth_spacing([1, 2, 3, 4, 6, 7, 8, 9])
    assert d["expected"] == 1.0 and d["candidate_missing"] == [5.0] and d["irregular"] == []
    assert (d["first"], d["last"], d["unique"]) == (1.0, 9.0, 8)


def test_change_of_spacing_is_not_missing_data():
    d = depth_spacing([1, 2, 3, 4, 5, 6, 7, 9, 11, 13])  # 1 m, then 2 m spacing
    assert d["candidate_missing"] == []
    d = depth_spacing([1, 2, 3, 4, 5, 10, 15, 20, 25])  # no dominant spacing: nothing judged
    assert d["expected"] is None and d["candidate_missing"] == [] and d["irregular"] == []
    d = depth_spacing([1, 2, 3, 4, 5, 6, 9.5, 10, 11, 12])
    assert d["candidate_missing"] == [] and (6.0, 9.5) in d["irregular"]
    assert depth_spacing([1, 2])["expected"] is None  # too few depths


def test_completeness_report_columns_and_placement():
    res = run(InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files()))
    p = res.payload or json.loads(gzip.decompress(res.payload_gz))
    comp = pd.DataFrame(p["completeness"]).set_index("Hole_ID")
    for col in ("First_Depth", "Last_Depth", "Unique_Depths", "Expected_Spacing_m", "Candidate_Missing_Depths",
                "Irregular_Gaps", "Invalid_Readings", "Beyond_EOH_Readings", "Collar_Elevation", "Elevation_Source",
                "Placement", "Data_Gap"):
        assert col in comp.columns
    h = comp.loc["FXDH2601"]
    assert h["Placement"] == "ABSOLUTE_3D" and h["Elevation_Source"] == "SURVEY_MEASURED"
    assert h["First_Depth"] == 1 and h["Unique_Depths"] >= 40 and h["Expected_Spacing_m"] == 1.0
    rel = comp.loc["FXDH2604"]  # no elevation and no DEM: relative only, pXRF not reported missing
    assert rel["Placement"] == "RELATIVE_ONLY" and rel["Data_Gap"].startswith("pXRF measured")


# ----------------------------------------------------------------------------- server input validation
def test_server_terrain_accepts_only_valid_crs_and_dem_references(start):  # noqa: F811
    from tests.test_server import DEMO, Browser

    _, base = start(DEMO)
    b = Browser(base)
    b.json("/api/session")
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"]
    for body in ({"crs_epsg": "abc"}, {"crs_epsg": 12}, {"dem": "../../etc"}, {"dem": "a b"}):
        code, r = b.post("/api/terrain", body)
        assert code == 400 and r["error_code"] == "INVALID_INPUT", body
    code, r = b.post("/api/terrain", {"crs_epsg": 32648})
    assert code == 200 and r["ok"]
    code, t = b.json("/api/terrain_report")
    assert t["collar_crs"]["status"] == "CONFIRMED_BY_USER" and t["collar_crs"]["epsg"] == 32648
