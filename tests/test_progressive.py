"""Progressive processing, stage isolation and failure diagnostics (SYNTHETIC data only).

The drillhole + pXRF model is handed out before terrain is read; a terrain failure never removes
it; one table that cannot be processed is left out and reported; an unexpected failure is
reported with stage, exception type, code location and a diagnostic ID - in the result and in
one structured log line without names, links or values.
"""

from __future__ import annotations

import logging

import pytest

pytest.importorskip("rasterio")

import ngm3d.engine as engine  # noqa: E402
from ngm3d.engine import ProcessRequest, process  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_terrain_audit import DRONE, alpha_with, geotiff, rgb, surface  # noqa: E402

RASTERS = {f"{DRONE}/dem.tif": geotiff(surface(), nodata=-9999.0),
           f"{DRONE}/orthomosaic.tif": geotiff(rgb(), dtype="uint8", photometric="RGB")}


def req(**kw) -> ProcessRequest:
    return ProcessRequest(source_url=syn.ALPHA_URL, **kw)


# ------------------------------------------------------------------ progressive delivery
def test_drillhole_model_is_handed_out_before_terrain():
    seen = []
    stages = []

    def on_model(res):
        seen.append((res.phase, res.status, res.summary["terrain_status"], res.summary["holes_absolute_3d"],
                     list(stages)))
    res = process(alpha_with(RASTERS), req(), progress=lambda s, d: stages.append(s), on_model=on_model)
    [(phase, status, terrain, holes_abs, before)] = seen
    assert phase == "drillholes" and status == "MODEL_READY" and terrain == "PENDING"
    assert "terrain" not in before  # delivered before any raster is read
    assert holes_abs == 5  # FXDH2604 has no measured elevation yet: relative preview until the DEM
    assert res.phase == "complete" and res.summary["terrain_status"] == "READY"
    assert res.summary["holes_absolute_3d"] == 6 and res.summary["collars_dem_derived"] == 1
    assert res.diagnostic["category"] == "ok" and len(res.diagnostic["id"]) == 8


def test_pending_terrain_is_shown_as_pending_in_discovery():
    seen = []
    process(alpha_with(RASTERS), req(), on_model=seen.append)
    steps = {s["key"]: s["state"] for s in seen[0].discovery["steps"]}
    assert steps["terrain"] == steps["dem"] == steps["ortho"] == "pending"
    assert "Terrain (DEM / orthophoto) is being added." in seen[0].message


def test_no_rasters_means_no_early_delivery_and_same_result():
    seen = []
    res = process(alpha_with({}), req(), on_model=seen.append)
    assert seen == [] and res.ok and res.summary["terrain_status"] == "NO_TERRAIN" and res.phase == "complete"


def test_terrain_failure_keeps_the_drillhole_model(monkeypatch, caplog):
    def broken(*a, **kw):
        raise RuntimeError("synthetic terrain failure")
    monkeypatch.setattr(engine, "build_terrain", broken)
    seen = []
    with caplog.at_level(logging.INFO, logger="ngm3d.engine"):
        res = process(alpha_with(RASTERS), req(), on_model=seen.append)
    assert res.ok and res.summary["holes_absolute_3d"] == 5 and res.payload_gz
    assert res.terrain_report["status"] == "FAILED" and res.summary["terrain_status"] == "FAILED"
    assert res.summary["run_status"] == "PARTIAL_SUCCESS"
    d = res.diagnostic["terrain"]
    assert d["exception_type"] == "RuntimeError" and d["stage"].startswith("terrain") and d["id"] == res.diagnostic["id"]
    assert any("engine.py" in loc for loc in d["location"])
    assert f"diagnostic ID {d['id']}" in res.message
    steps = {s["key"]: s["state"] for s in res.discovery["steps"]}
    assert steps["terrain"] == "warning" and steps["holes"] == "done"
    assert "synthetic terrain failure" not in caplog.text  # messages never logged
    assert f"terrain stage failed diag={d['id']} exception=RuntimeError" in caplog.text


def test_terrain_failure_without_on_model_still_returns_the_model(monkeypatch):
    def oom(*a, **kw):
        raise MemoryError
    monkeypatch.setattr(engine, "build_terrain", oom)
    res = process(alpha_with(RASTERS), req())
    assert res.ok and res.summary["terrain_status"] == "FAILED"
    assert res.diagnostic["terrain"]["category"] == "memory"


def test_cancel_during_terrain_keeps_the_delivered_model():
    flag = {"stop": False}

    def on_model(res):
        flag["stop"] = True  # the user cancels once the drillholes are shown
    res = process(alpha_with(RASTERS), req(), cancelled=lambda: flag["stop"], on_model=on_model)
    assert res.ok and res.summary["terrain_status"] == "CANCELLED"
    assert "Terrain was cancelled" in res.message


# ------------------------------------------------------------------ per-table isolation
def test_a_table_that_cannot_be_processed_is_left_out_and_reported(monkeypatch):
    real = engine.normalize_pxrf_tables

    def flaky(tables, *a, **kw):
        if any("Bruker" in t.source.name for t in tables):
            raise KeyError("synthetic normaliser defect")
        return real(tables, *a, **kw)
    monkeypatch.setattr(engine, "normalize_pxrf_tables", flaky)
    res = process(alpha_with({}), req())
    assert res.ok and res.summary["run_status"] == "PARTIAL_SUCCESS"
    fails = res.discovery["table_failures"]
    assert fails and all("Bruker" in f["file"] and f["exception_type"] == "KeyError" for f in fails)
    assert res.summary["tables_not_processed"] == len(fails)
    assert any(i["code"] == "TABLE_NOT_PROCESSED" for i in res.qaqc_report["issues"])
    assert res.message.startswith("Partial success:") and "table(s) could not be processed" in res.message


# ------------------------------------------------------------------ failure diagnostics
def test_unexpected_failure_reports_stage_type_location_and_keeps_discovery(monkeypatch, caplog):
    def defect(*a, **kw):
        raise ValueError("cell value 123.4 must never reach a log")
    monkeypatch.setattr(engine, "element_statistics", defect)
    with caplog.at_level(logging.INFO, logger="ngm3d.engine"):
        res = process(alpha_with({}), req())
    assert res.status == "FAILED" and res.error_code == "INTERNAL_ERROR"
    d = res.diagnostic
    assert d["category"] == "internal" and d["stage"] == "qaqc_xyz" and d["exception_type"] == "ValueError"
    assert d["last_ok"] == "normalise" and d["files_listed"] > 0 and d["files_read"] > 0
    assert any(loc.startswith("engine.py:") for loc in d["location"])
    assert d["id"] in res.message and "qaqc_xyz" in res.message and "ValueError" in res.message
    keys = [s["key"] for s in res.discovery["steps"]]
    assert keys == ["project", "listing", "read_tables", "failed_stage"]
    assert res.discovery["run_status"] == "FAILED" and res.discovery["file_reports"]
    line = [r.getMessage() for r in caplog.records if r.getMessage().startswith("run diag=")]
    assert len(line) == 1 and f"run diag={d['id']} status=FAILED code=INTERNAL_ERROR" in line[0]
    assert "stage=qaqc_xyz" in line[0] and "exception=ValueError" in line[0] and "engine.py:" in line[0]
    for secret in ("123.4", syn.ALPHA_NAME, syn.ALPHA_FOLDER_ID, "FXDH"):
        assert secret not in caplog.text


def test_out_of_memory_is_its_own_category(monkeypatch):
    def oom(*a, **kw):
        raise MemoryError
    monkeypatch.setattr(engine, "trace_polylines", oom)
    res = process(alpha_with({}), req())
    assert res.error_code == "OUT_OF_MEMORY" and res.diagnostic["category"] == "memory"
    assert "ran out of memory" in res.message and "larger instance" in res.diagnostic["resolution"]


def test_successful_run_logs_one_line_without_names(caplog):
    with caplog.at_level(logging.INFO, logger="ngm3d.engine"):
        res = process(alpha_with({}), req())
    assert res.ok
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("run diag=")]
    assert "status=MODEL_READY" in line and "category=ok" in line
    assert syn.ALPHA_NAME not in caplog.text and "FXDH" not in caplog.text


def test_access_failure_keeps_listing_and_category(monkeypatch):
    from ngm3d.connectors.base import SourceAccessError
    con = alpha_with({})

    def denied(sf):
        raise SourceAccessError("AUTH_EXPIRED", "Sign in again.")
    monkeypatch.setattr(con, "fetch", denied)
    res = process(con, req())
    assert res.error_code == "AUTH_EXPIRED" and res.diagnostic["category"] == "drive"
    keys = [s["key"] for s in res.discovery["steps"]]
    assert keys[:2] == ["project", "listing"] and keys[-1] == "failed_stage"
    assert res.discovery["access_issues"][0]["code"] == "AUTH_EXPIRED"


# ------------------------------------------------------------------ table limits are part of the outcome
def test_tables_beyond_the_limits_are_reported_in_the_run(monkeypatch):
    from ngm3d.discovery.tables import TableLimits

    monkeypatch.setattr(TableLimits, "from_config", classmethod(lambda cls: cls(max_sheet_cells=1000)))
    res = process(alpha_with({}), req())
    s = res.summary
    assert s["files_over_limits"] > 0
    keys = [st["key"] for st in res.discovery["steps"]]
    assert keys[keys.index("access") + 1] == "limits"
    step = res.discovery["steps"][keys.index("limits")]
    assert step["count"] == s["files_over_limits"] and step["files"] and "Source files" in step["detail"]
    over = [r for r in res.manifest["discovery"] if r.get("limits")]
    assert over and all(lim["code"] == "SHEET_TOO_LARGE" for r in over for lim in r["limits"])
    if res.ok:
        assert s["run_status"] == "PARTIAL_SUCCESS" and "exceeded this server's memory limits" in res.message
