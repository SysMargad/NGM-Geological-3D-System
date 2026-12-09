"""Drillhole inclusion audit, master-project discovery and real-terrain integration.

The rasters here are SYNTHETIC test rasters generated in memory for these tests only (a smooth
surface through the synthetic fixture's collar elevations, a test RGB pattern, a fake index):
they exercise the code paths and are never shipped or shown as real terrain."""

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
from ngm3d.engine import ProcessRequest, process, sanitize_mapping, terrain_update  # noqa: E402
from ngm3d.terrain import build_terrain  # noqa: E402
from ngm3d.terrain.classify import descend_folder, keep_file  # noqa: E402
from ngm3d.validation.audit import NOTES, REASONS  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402

X0, Y1, RES, W, H = 599000.0, 5101500.0, 5.0, 500, 400  # 2.5 x 2 km around the synthetic collars
MEASURED = {(600100.0, 5100200.0): 1250.0, (600300.0, 5100150.0): 1248.5, (600250.0, 5100400.0): 1255.0,
            (600500.0, 5100300.0): 1260.0, (600700.0, 5100500.0): 1262.0}
DRONE = "1. Exploration Stage/1. Geological Data Acquisition/6. Drone/UAV 2026"


def geotiff(arr, crs="EPSG:32648", x0=X0, y1=Y1, res=RES, dtype="float32", nodata=None, photometric=None,
            overviews=True) -> bytes:
    count = 1 if arr.ndim == 2 else arr.shape[0]
    prof = dict(driver="GTiff", width=arr.shape[-1], height=arr.shape[-2], count=count, dtype=dtype,
                transform=from_origin(x0, y1, res, res), nodata=nodata, tiled=True, blockxsize=128,
                blockysize=128, compress="deflate")
    if crs:
        prof["crs"] = crs
    if photometric:
        prof["photometric"] = photometric
    with MemoryFile() as mf:
        with mf.open(**prof) as ds:
            ds.write(arr if arr.ndim == 3 else arr[None])
            if overviews:
                ds.build_overviews([2, 4, 8])
        return mf.read()


def surface(offset=0.0) -> np.ndarray:
    """Smooth test surface through the measured synthetic collar elevations (inverse distance)."""
    yy, xx = np.mgrid[0:H, 0:W]
    x, y = X0 + (xx + 0.5) * RES, Y1 - (yy + 0.5) * RES
    num = np.zeros((H, W))
    den = np.zeros((H, W))
    for (cx, cy), z in MEASURED.items():
        w = 1.0 / ((x - cx) ** 2 + (y - cy) ** 2 + 1.0) ** 1.5
        num += w * z
        den += w
    return (num / den + offset).astype("float32")


def rgb() -> np.ndarray:
    yy, xx = np.mgrid[0:H, 0:W]
    return np.stack([(xx % 256), (yy % 256), np.full_like(xx, 90)]).astype("uint8")


def alpha_with(extra: dict[str, bytes]) -> InMemoryConnector:
    files = {**syn.alpha_files(), **extra}
    return InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, files)


def run(con, **kw):
    return process(con, ProcessRequest(source_url=syn.ALPHA_URL, **kw))


def audit(res) -> pd.DataFrame:
    return pd.DataFrame(res.audit).set_index("Hole_ID")


# ----------------------------------------------------------------------------- audit
def test_every_discovered_hole_is_reported_with_a_reason():
    res = run(alpha_with({}))
    assert res.status == "MODEL_READY"
    s = res.summary
    assert (s["holes_discovered"], s["holes_absolute_3d"], s["holes_relative_only"], s["holes_excluded"]) == (8, 5, 1, 2)
    assert s["holes_absolute_3d"] + s["holes_relative_only"] + s["holes_excluded"] == s["holes_discovered"]
    assert s["holes_in_3d"] == s["holes_absolute_3d"]
    a = audit(res)
    rel = a.loc["FXDH2604"]  # collar without elevation: relative preview only, never Z = 0
    assert rel["Relative_Preview_Only"] and not rel["Included_Absolute_3D"]
    assert rel["Exclusion_Reason"] == "missing_elevation" and pd.isna(rel["Elevation"])
    planned = a.loc["FXDH2701"]  # only in the planned/design collar table
    assert planned["Hole_Status"] == "PLANNED_NOT_DRILLED" and planned["Exclusion_Reason"] == "planned_hole_only"
    odd = a.loc["FXHD2605"]  # unexpected ID in pXRF data: audited, with a typo hint, never merged
    assert odd["Hole_Status"] == "PXRF_ONLY_NO_COLLAR" and odd["Possible_Typo_Of"] == "FXDH2605"
    assert "missing_collar_coordinates" in odd["Exclusion_Reason"] and "id_not_in_collar_table" in odd["Notes"]
    for h in ("FXDH2601", "FXDH2602", "FXDH2603", "FXDH2605", "FXDH2606"):
        assert a.loc[h, "Included_Absolute_3D"] and a.loc[h, "Elevation_Source"] == "SURVEY_MEASURED"
    for codes in a["Exclusion_Reason"]:
        assert all(c.strip() in REASONS for c in codes.split(";") if c.strip())
    for codes in a["Notes"]:
        assert all(c.strip() in REASONS + NOTES for c in codes.split(";") if c.strip())
    assert "## 6. Drillhole inclusion audit" in res.report_md and "## 7. Terrain" in res.report_md
    assert s["terrain_status"] == "NO_TERRAIN" and res.terrain_gz is None  # nothing fabricated
    steps = {x["key"]: x for x in res.discovery["steps"]}
    assert steps["dem"]["state"] == "missing" and steps["ortho"]["state"] == "missing"
    assert steps["collar_files"]["files"][0]["name"] == "FXA_COLLAR.xlsx"


def test_hole_filter_is_reported_not_silent():
    res = run(alpha_with({}), holes=["FXDH2601", "FXDH2602"])
    a = audit(res)
    assert a.loc["FXDH2603", "Exclusion_Reason"] == "filtered_out_by_ui"
    assert res.summary["holes_filtered_out"] == res.summary["holes_discovered"] - 2


def test_hole_named_only_in_a_folder_is_discovered():
    res = run(alpha_with({"1. Alpha North/FXDH2611/04. Logs/notes.pdf": b"%PDF-1.4"}))
    a = audit(res)
    assert a.loc["FXDH2611", "Discovered_From"] == "file_name" and a.loc["FXDH2611", "Hole_Status"] == "MENTIONED_ONLY"


# ----------------------------------------------------------------------------- terrain
def test_dem_and_ortho_from_the_master_folder_and_dem_derived_elevation():
    files = {f"{DRONE}/dem.tif": geotiff(surface(), nodata=-9999.0),
             f"{DRONE}/orthomosaic.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}
    con = alpha_with(files)
    res = process(con, ProcessRequest(source_url=syn.ALPHA_URL), retain=True)
    s = res.summary
    assert res.status == "MODEL_READY" and s["terrain_status"] == "READY"
    # v5.1 lightweight first: Generate shows the DEM as a coarse surface; v5.2 drapes the orthophoto on it at once
    assert s["terrain_dem_used"] == ["dem.tif"] and s["terrain_texture_used"] == ["orthomosaic.tif"]
    first = json.loads(gzip.decompress(res.terrain_gz))["patches"]
    assert [p.get("overview") for p in first] == [True] and first[0]["hs"] and first[0]["rgb"] and first[0]["a"]
    assert first[0]["texture"] == "ortho" and first[0]["ortho"] == ["orthomosaic.tif"]
    assert res.terrain_report["statuses"]["ortho"]["status"] == "LOADED"
    a = audit(res)
    hole = a.loc["FXDH2604"]  # no measured elevation -> DEM-derived, now in absolute 3D
    assert hole["Elevation_Source"] == "DEM_DERIVED" and hole["Included_Absolute_3D"]
    assert "elevation_dem_derived" in hole["Notes"] and abs(hole["Elevation"] - hole["DEM_Elevation"]) < 1e-6
    assert s["collars_dem_derived"] == 1 and s["holes_absolute_3d"] == 6
    for (e, n), z in MEASURED.items():  # measured elevations are kept, never snapped to the DEM
        row = a[(a["Easting"] == e) & (a["Northing"] == n)].iloc[0]
        assert row["Elevation"] == z and row["Elevation_Source"] == "SURVEY_MEASURED"
        assert abs(row["DEM_Discrepancy_m"]) < 5
    rep = res.terrain_report
    assert rep["vertical"][0]["status"] == "CONSISTENT_WITH_MEASURED_COLLARS"
    total = sum(len(v) for k, v in files.items())
    b0 = con.range_bytes
    # windowed, decimated reads, each range read once (these 0.5 MB fixtures fit in one read chunk; the 1.3 GB
    # production-shape DEM of test_v51_dem checks the "never the whole raster" bound)
    assert 0 < b0 <= total
    area = next(a_ for g in rep["groups"] for a_ in g.get("areas") or [])
    res = terrain_update(con, res.retained, area=area, model=res)  # the area selected in the page
    assert res.ok and res.summary["terrain_texture_used"] == ["orthomosaic.tif"]
    allp = json.loads(gzip.decompress(res.terrain_gz))["patches"]
    patches = [p for p in allp if not p.get("overview")]
    ov = [p for p in allp if p.get("overview")]  # v4.6: ~20 m project overview around the area patch
    assert len(ov) == 1 and ov[0]["cell"] >= 20 and ov[0]["hs"] and ov[0]["rgb"]  # v5.2: overview draped too
    assert len(patches) == 1 and not patches[0]["flat"] and patches[0]["rgb"] and patches[0]["hs"]
    assert patches[0]["label"] and 1240 < patches[0]["z_min"] < patches[0]["z_max"] < 1270
    assert 0 < con.range_bytes - b0 <= total  # the area load: again windowed reads, each range once
    payload_holes = {h["id"]: h for h in json.loads(gzip.decompress(res.payload_gz))["holes"]}
    assert payload_holes["FXDH2604"]["zsrc"] == "DEM_DERIVED"


def test_dem_with_vertical_offset_is_not_used_for_elevation():
    res = run(alpha_with({f"{DRONE}/dtm.tif": geotiff(surface(offset=45.0))}))
    a = audit(res)
    assert res.terrain_report["vertical"][0]["status"] == "CONSTANT_OFFSET"
    assert a.loc["FXDH2604", "Relative_Preview_Only"] and a.loc["FXDH2604", "Elevation_Source"] == ""
    assert "dem_vertical_not_verified" in a.loc["FXDH2604", "Notes"]
    assert a.loc["FXDH2601", "DEM_Discrepancy_m"] == pytest.approx(-45, abs=3)
    assert res.summary["collars_dem_derived"] == 0


def test_ortho_without_dem_is_a_labelled_flat_preview():
    res = run(alpha_with({f"{DRONE}/ortho.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}))
    assert res.summary["terrain_status"] == "FLAT_ONLY" and res.summary["collars_dem_derived"] == 0
    p = json.loads(gzip.decompress(res.terrain_gz))["patches"][0]
    assert p["flat"] and p["z"] is None and p["flat_z"] == 1255.0 and p["rgb"]


def test_spectral_and_geophysics_rasters_never_become_elevation():
    yy, xx = np.mgrid[0:H, 0:W]
    index = (np.sin(xx / 30.0) * 0.6).astype("float32")
    files = {"RS/FeOx_index.tif": geotiff(index),
             f"{DRONE}/dem.tif": geotiff(index),  # named DEM, but the content is an index
             "Processing/TMI_rtp.tif": geotiff(surface()),  # elevation-like values, derived name
             # an 'other acquisition' folder: not relevant to drillholes/terrain -> not read at all
             "Geophysics/Magnetics/TMI_grid.tif": geotiff(surface())}
    res = run(alpha_with(files))
    st = {r["name"]: r for r in res.terrain_report["rasters"]}
    assert st["FeOx_index.tif"]["status"] == "DERIVED_PRODUCT"
    assert st["dem.tif"]["status"] == "DERIVED_PRODUCT" and st["dem.tif"]["content"] == "spectral_index"
    assert st["TMI_rtp.tif"]["status"] == "DERIVED_PRODUCT"
    assert "TMI_grid.tif" not in st and "Geophysics/Magnetics/TMI_grid.tif" in res.discovery["listing"]["other_skipped"]
    assert res.summary["terrain_status"] == "NOT_ALIGNED" and res.terrain_gz is None


def test_reprojected_dem_is_used_and_raster_without_crs_is_not():
    from rasterio.warp import transform_bounds

    lon0, lat0, lon1, lat1 = transform_bounds("EPSG:32648", "EPSG:4326", X0, Y1 - H * RES, X0 + W * RES, Y1)
    geo_res = (lon1 - lon0) / W
    files = {f"{DRONE}/dem_wgs84.tif": geotiff(surface(), crs="EPSG:4326", x0=lon0, y1=lat1, res=geo_res),
             f"{DRONE}/dem_nocrs.tif": geotiff(surface(), crs=None)}
    res = run(alpha_with(files))
    st = {r["name"]: r for r in res.terrain_report["rasters"]}
    assert st["dem_wgs84.tif"]["alignment"] == "REPROJECTED" and "terrain geometry" in st["dem_wgs84.tif"]["used_for"]
    assert st["dem_nocrs.tif"]["alignment"] == "RASTER_CRS_MISSING" and not st["dem_nocrs.tif"]["used_for"]


def _collars():
    rows = [("A1", e, n, z, "SURVEY_MEASURED") for (e, n), z in MEASURED.items()]
    rows.append(("A9", 600400.0, 5100600.0, None, None))
    return pd.DataFrame(rows, columns=["Hole_ID", "Easting", "Northing", "Elevation", "Elevation_Source"]).assign(
        Hole_ID=lambda d: [f"A{i}" for i in range(len(d))])


def _con(files):
    con = InMemoryConnector("1TerrainFolder00000000000000000", "T", files)
    root = con.resolve("https://drive.google.com/drive/folders/1TerrainFolder00000000000000000")
    return con, con.list_tree(root, keep_file, descend_folder)


def test_unknown_collar_crs_gives_a_hint_but_no_overlay():
    con, files = _con({"dem.tif": geotiff(surface())})
    r = build_terrain(con, files, _collars(), {"status": "UNKNOWN", "epsg": None})
    assert r.status == "NOT_ALIGNED" and not r.patches and not r.filled
    assert any("EPSG:32648" in h for h in r.hints)  # suggestion only - never applied


def test_no_overlap_and_unsupported_formats():
    con, files = _con({"far/dem.tif": geotiff(surface(), x0=X0 + 50000), "survey_block.ecw": b"\0" * 64,
                       "lidar/cloud.laz": b"LASF", "bounds.kml": b"<kml/>"})
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    st = {x["name"]: x for x in r.rasters}
    assert st["dem.tif"]["alignment"] == "NO_OVERLAP"
    assert st["survey_block.ecw"]["status"] == "ECW_DECODER_UNAVAILABLE" and "GeoTIFF" in st["survey_block.ecw"]["note"]
    assert {o["kind"] for o in r.other_files} == {"point_cloud", "vector"} and r.status == "NOT_ALIGNED"


def test_unnamed_elevation_raster_needs_a_role_and_override_respects_content():
    con, files = _con({"sas17.tif": geotiff(surface()), "photo_rgb.tif": geotiff(rgb(), dtype="uint8")})
    crs = {"status": "STATED_IN_SOURCE", "epsg": 32648}
    r = build_terrain(con, files, _collars(), crs)
    st = {x["name"]: x for x in r.rasters}
    assert st["sas17.tif"]["status"] == "ELEVATION_UNCONFIRMED" and not st["sas17.tif"]["used_for"]
    fid = st["sas17.tif"]["file_id"]
    r2 = build_terrain(con, files, _collars(), crs, roles={fid: "dem", st["photo_rgb.tif"]["file_id"]: "dem"})
    st2 = {x["name"]: x for x in r2.rasters}
    assert "terrain geometry" in st2["sas17.tif"]["used_for"]
    assert st2["photo_rgb.tif"]["status"] == "OVERRIDE_REJECTED_CONTENT"  # an RGB image cannot be a DEM


def test_dem_preferred_over_dsm_and_tiles_mosaicked():
    z = surface()
    half = W // 2
    files = {"dem_west.tif": geotiff(np.ascontiguousarray(z[:, :half])),
             "dem_east.tif": geotiff(np.ascontiguousarray(z[:, half:]), x0=X0 + half * RES),
             "dsm.tif": geotiff(z + 3)}
    con, listed = _con(files)
    r = build_terrain(con, listed, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648},
                      area_holes=set(_collars()["Hole_ID"]))  # v5.1: area detail on selection
    p = [x for x in r.patches if not x.get("overview")][0]
    assert p["dem_role"] == "dem" and sorted(p["dem"]) == ["dem_east.tif", "dem_west.tif"]
    assert p["coverage_dem"] > 0.95 and "dsm.tif" not in p["dem"]


def test_read_budget_stops_cleanly(monkeypatch):
    small = {**config.system()["terrain"], "max_read_mb": 0.01}  # system() returns a copy each call
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: small)
    con, files = _con({"dem.tif": geotiff(surface())})
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    assert r.status in ("NOT_ALIGNED", "FAILED") and not r.patches and not r.filled
    assert any(x["status"] == "READ_BUDGET_EXCEEDED" for x in r.rasters)


# ----------------------------------------------------------------------------- master project listing
def test_master_listing_skips_budget_media_and_keeps_data():
    extra = {"6. Budget/2026 budget.xlsx": syn.csv_bytes([["Hole_ID", "Easting"], ["FXDH9999", 1]]),
             f"{DRONE}/raw/DJI_0001.JPG": b"\xff\xd8", f"{DRONE}/report.docx": b"PK"}
    res = run(alpha_with(extra))
    paths = {f["path"] + "/" + f["name"] for f in res.manifest["files"]}
    assert not any("Budget" in p or p.endswith(".JPG") or p.endswith(".docx") for p in paths)
    assert res.summary["folders_skipped"] == 1 and "FXDH9999" not in audit(res).index


def test_cancel_stops_processing():
    res = process(alpha_with({}), ProcessRequest(source_url=syn.ALPHA_URL), cancelled=lambda: True)
    assert res.status == "FAILED" and res.error_code == "CANCELLED"


def test_terrain_roles_are_sanitized():
    m = sanitize_mapping({"terrain_roles": {"1AbC_d-9": "dem", "bad id!": "dem", "x": "elevation"}}, "u@example.org")
    assert m["terrain_roles"] == {"1AbC_d-9": "dem"}


def test_runtime_i18n_keys_exist():
    from ngm3d.terrain.build import TerrainResult  # noqa: F401
    from tests.test_dashboard import _i18n_keys

    mn, en = _i18n_keys()
    need = ({f"reason_{c}" for c in REASONS + NOTES}
            | {f"tstat_{s}" for s in ("ready", "partial", "flat_only", "no_terrain", "not_aligned", "failed", "disabled")}
            | {f"hs_{s}" for s in ("drilled_with_pxrf", "drilled_no_pxrf", "pxrf_only_no_collar", "planned_not_drilled",
                                   "mentioned_only")}
            | {f"ds_{k}" for k in ("project", "listing", "access", "collar_files", "pxrf_files", "survey_files", "dem",
                                   "ortho", "crs", "terrain", "holes", "model")})
    # Google Drive access diagnostics (v4.1): every category, operation, code and run status has MN + EN text
    from ngm3d.connectors.drive_errors import CATEGORIES, OPERATIONS, RESOLUTION

    need |= ({f"cat_{c}" for c in CATEGORIES} | {f"op_{o}" for o in OPERATIONS} | {f"res_{c.lower()}" for c in RESOLUTION}
             | {f"run_{r}" for r in ("success", "partial_success", "failed")} | {"fs_failed", "fs_skipped"}
             | {f"ak_{k}" for k in ("folder", "file", "shortcut")})
    # v4.2: progressive terrain, table limits and the diagnostic report (categories from engine.RESOLUTIONS)
    from ngm3d.engine import RESOLUTIONS

    need |= ({f"dcat_{c}" for c in RESOLUTIONS} | {f"dres_{c}" for c in RESOLUTIONS} | {"dcat_ok"}
             | {f"tstat_{s}" for s in ("pending", "cancelled")}
             | {f"ds_{k}" for k in ("read_tables", "failed_stage", "limits", "table_failures", "files_read")}
             | {"drillholes_ready", "job_lost", "diag_btn", "diag_title", "diag_note", "diag_terrain"})
    # v4.8: the memory state of the instance (ngm3d/memory.py STATES) shown next to the server boot ID
    from ngm3d.memory import STATES

    need |= {f"srv_mem_state_{x.lower()}" for x in STATES} | {"memory_budget_title", "lost_boot", "srv_boot", "srv_memory"}
    assert need - mn == set() and need - en == set()


def test_striped_raster_window_estimate_counts_full_rows(monkeypatch):
    """An untiled GeoTIFF without overviews is read in full-width strips: when that exceeds the
    budget the reader stops before reading and asks for a COG, instead of exhausting memory/time."""
    small = {**config.system()["terrain"], "max_read_mb": 1.2, "sample_mb": 0.05, "chunk_kb": 64, "readahead_chunks": 1}
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: small)
    yy, xx = np.mgrid[0:H, 0:4 * W]
    noisy = (1250 + np.sin(xx * 1.7) * np.cos(yy * 2.3) * 20).astype("float32")  # compresses poorly
    with MemoryFile() as mf:
        with mf.open(driver="GTiff", width=4 * W, height=H, count=1, dtype="float32", crs="EPSG:32648",
                     transform=from_origin(X0 - 3 * W * RES, Y1, RES, RES)) as ds:  # striped, no overviews
            ds.write(noisy[None])
        data = mf.read()
    con, files = _con({"dem.tif": data})
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    row = next(x for x in r.rasters if x["name"] == "dem.tif")
    assert "WINDOW_TOO_LARGE" in row["note"] and "COG" in row["note"] and not r.patches
    assert con.range_bytes < 0.8 * 1048576  # stopped before the window read


def test_striped_raster_without_overviews_is_row_sampled_within_the_budget(monkeypatch):
    """v4.8: a plain striped DEM export too large to read as a window gives a coarse terrain from the
    rows its grid needs (real heights, read in small ranges) instead of no terrain; the heights agree
    with an averaged read of the same surface and far less than the window is downloaded."""
    small = {**config.system()["terrain"], "max_read_mb": 6.0, "sample_mb": 0.05, "chunk_kb": 64,
             "readahead_chunks": 1, "row_sample_chunk_kb": 8, "grid_max_cells": 64,
             "overview_enabled": False}
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: small)
    fine = np.kron(surface(), np.ones((5, 5), dtype="float32"))  # 1 m cells, 2500 x 2000 = 20 MB float32
    with MemoryFile() as mf:
        with mf.open(driver="GTiff", width=fine.shape[1], height=fine.shape[0], count=1, dtype="float32",
                     crs="EPSG:32648", transform=from_origin(X0, Y1, 1.0, 1.0)) as ds:  # striped, no overviews
            ds.write(fine[None])
        striped = mf.read()
    con, files = _con({"dem.tif": striped})
    r = build_terrain(con, files, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    row = next(x for x in r.rasters if x["name"] == "dem.tif")
    assert row["layout"]["kind"] == "STRIPED" and row["read_mode"]["mode"] == "ROW_SAMPLED", row
    assert r.status == "READY" and r.patches and not r.patches[0]["flat"]
    assert con.range_bytes < 0.4 * len(striped)  # only the sampled strips
    monkeypatch.setattr("ngm3d.terrain.build.tcfg", lambda: {**small, "max_read_mb": 200.0})
    con2, files2 = _con({"dem.tif": striped})
    ref = build_terrain(con2, files2, _collars(), {"status": "STATED_IN_SOURCE", "epsg": 32648})
    assert "read_mode" not in next(x for x in ref.rasters if x["name"] == "dem.tif")  # averaged window
    a = np.array([np.nan if v is None else v for v in r.patches[0]["z"]], dtype=float)
    b = np.array([np.nan if v is None else v for v in ref.patches[0]["z"]], dtype=float)
    both = np.isfinite(a) & np.isfinite(b)
    assert both.mean() > 0.9 and np.nanmax(np.abs(a[both] - b[both])) < 2.0


def test_demo_router_reads_rasters_in_ranges():
    from ngm3d.dashboard.demo import MultiFolderConnector

    files = {f"{DRONE}/dem.tif": geotiff(surface(), nodata=-9999.0)}
    con = MultiFolderConnector({syn.ALPHA_FOLDER_ID: alpha_with(files)})
    res = run(con)
    assert res.summary["terrain_status"] == "READY" and res.summary["collars_dem_derived"] == 1
