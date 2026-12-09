"""Background processing jobs: start, poll, drillholes first, cancel, time limit, expiry, isolation,
and JSON error answers with a diagnostic ID (SYNTHETIC data, in memory, local test server)."""

from __future__ import annotations

import logging
import threading
import time

import pytest

pytest.importorskip("rasterio")

import ngm3d.engine as engine  # noqa: E402
from ngm3d.dashboard.server import Handler  # noqa: E402
from ngm3d.engine import ProcessingError  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_progressive import RASTERS, alpha_no_crs  # noqa: E402
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401
from tests.test_terrain_audit import alpha_with  # noqa: E402


@pytest.fixture
def server(start):  # noqa: F811
    srv, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    return srv, base


@pytest.fixture
def server_crs_wait(start):  # noqa: F811
    """v5.2: the drillhole model is published before the terrain only while the collar CRS waits for the user."""
    srv, base = start(DEMO, connector_factory=lambda s: alpha_no_crs(RASTERS))
    return srv, base


@pytest.fixture
def gate(monkeypatch):
    """Terrain waits until the test opens the gate (or the job is cancelled)."""
    opened = threading.Event()
    real = engine.build_terrain

    def slow(*a, **kw):
        while not opened.wait(0.05):
            if kw["cancelled"]():
                raise ProcessingError("CANCELLED", "cancelled")
        return real(*a, **kw)
    monkeypatch.setattr(engine, "build_terrain", slow)
    yield opened
    opened.set()


def wait_for(b: Browser, cond, seconds: float = 60):
    end = time.time() + seconds
    while time.time() < end:
        code, p = b.json("/api/progress")
        if cond(p):
            return p
        time.sleep(0.05)
    raise AssertionError(f"timeout; last progress {p}")


def start_job(b: Browser, **body):
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL, "async": True, **body})
    assert code == 202 and r["accepted"] and r["job_id"]
    return r["job_id"]


def job_done(p) -> bool:
    return (p.get("job") or {}).get("state") == "done"


def test_drillholes_are_shown_while_terrain_is_read(server_crs_wait, gate):
    b = Browser(server_crs_wait[1])
    job_id = start_job(b)
    p = wait_for(b, lambda p: p.get("phase") == "drillholes")
    assert p["running"] and p["job"]["id"] == job_id and p["model_version"] == 1
    code, s = b.json("/api/session")
    assert s["busy"] and s["model"]["phase"] == "drillholes" and s["model"]["summary"]["terrain_status"] == "PENDING"
    assert b.req("/api/model")[0] == 200  # the drillhole model can be drawn now
    assert b.json("/api/job")[0] == 202
    assert b.post("/api/crs", {"crs_epsg": 32648})[0] in (200, 202)  # confirmed while the terrain waits
    gate.set()
    p = wait_for(b, job_done)
    code, j = b.json("/api/job")
    # the CRS arrived while the terrain step was already running: the coordinator applies it in one follow-up
    # terrain step of the same job (bounded), so the run ends with the DEM terrain in the confirmed CRS
    assert p["stage"] == "done" and p["model_version"] in (2, 3), j["result"].get("auto")
    assert j["result"]["auto"]["crs_steps"] <= 1
    assert code == 200 and j["http_status"] == 200 and j["result"]["ok"] and j["result"]["replaced"]
    assert j["result"]["model"]["phase"] == "complete" and j["result"]["diagnostic"]["category"] == "ok"
    code, s = b.json("/api/session")
    assert not s["busy"] and s["model"]["summary"]["terrain_status"] == "READY"
    assert b.req("/api/terrain")[0] == 200


def test_second_job_in_the_same_session_is_refused(server, gate):
    b = Browser(server[1])
    start_job(b)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL, "async": True})
    assert code == 409 and r["error_code"] == "BUSY"
    gate.set()
    wait_for(b, job_done)


def test_cancel_during_terrain_keeps_the_drillhole_model(server_crs_wait, gate):
    b = Browser(server_crs_wait[1])
    start_job(b)
    wait_for(b, lambda p: p.get("phase") == "drillholes")
    code, r = b.post("/api/cancel")
    assert code == 200 and r["running"]
    wait_for(b, job_done)
    code, j = b.json("/api/job")
    assert j["result"]["ok"] and j["result"]["model"]["summary"]["terrain_status"] == "CANCELLED"
    assert b.json("/api/session")[1]["model"]["phase"] == "complete"


def test_clear_during_a_job_discards_its_result(server_crs_wait, gate):
    b = Browser(server_crs_wait[1])
    start_job(b)
    wait_for(b, lambda p: p.get("phase") == "drillholes")
    assert b.post("/api/clear")[0] == 200
    gate.set()
    end = time.time() + 30
    while b.json("/api/session")[1]["busy"] and time.time() < end:
        time.sleep(0.05)
    code, s = b.json("/api/session")
    assert s["model"] is None and not s["busy"]
    assert b.json("/api/job")[0] == 404


def test_v52_progress_shows_the_eight_stages_as_the_backend_runs_them(server, gate):
    b = Browser(server[1])
    start_job(b)
    p = wait_for(b, lambda p: any(x["key"] == "dem" and x["state"] == "RUNNING"
                                  for x in (p.get("run_stages") or {}).get("stages", [])))
    rs = {x["key"]: x for x in p["run_stages"]["stages"]}
    assert [x["key"] for x in p["run_stages"]["stages"]] == ["discovery", "collars", "dem", "ortho", "geometry",
                                                             "pxrf", "unified", "validation"]
    assert rs["discovery"]["state"] == rs["collars"]["state"] == "COMPLETED"
    assert rs["collars"]["info"]["crs_status"] == "STATED_IN_SOURCE" and rs["collars"]["files_done"] == 1
    # DEM and orthophoto are processed together by the terrain builder: shown as concurrent, nothing after them
    assert rs["ortho"]["state"] == "RUNNING" and set(p["run_stages"]["concurrent"]) == {"dem", "ortho"}
    assert all(rs[k]["state"] == "PENDING" for k in ("geometry", "pxrf", "unified", "validation"))
    assert p["run_stages"]["elapsed_s"] >= 0 and "used_mb" in p["run_stages"]["memory"]
    assert p.get("phase") != "drillholes"  # no drillhole-only model before the terrain (v5.2 order)
    gate.set()
    p = wait_for(b, job_done)
    rs = {x["key"]: x for x in p["run_stages"]["stages"]}
    assert all(x["state"] == "COMPLETED" for x in rs.values()), [(k, x["state"], x["reason"]) for k, x in rs.items()]
    assert rs["pxrf"]["info"]["readings"] > 0 and rs["pxrf"]["batch"] == 1 and p["run_stages"]["finished"]
    code, j = b.json("/api/job")
    assert j["result"]["run_stages"]["stages"][-1]["state"] == "COMPLETED"
    assert j["result"]["model"]["summary"]["run_status"] == "COMPLETE_SUCCESS"


def test_time_limit_before_the_model_is_reported(server, monkeypatch):
    real = engine.discover

    def slow_discover(*a, **kw):
        end = time.time() + 30
        while time.time() < end:  # stands for a very slow source; the job's time limit stops it
            kw["on_file"](1, 1, a[0][0])
            time.sleep(0.05)
        return real(*a, **kw)
    monkeypatch.setattr(engine, "discover", slow_discover)
    srv, base = server
    srv.app.cfg.max_job_seconds = 0.3
    srv.app.cfg.hard_stop_grace_s = 0  # one step overruns the job limit: the hard stop ends it
    b = Browser(base)
    start_job(b)
    wait_for(b, job_done)
    code, j = b.json("/api/job")
    r = j["result"]
    assert j["http_status"] == 503 and r["error_code"] == "TIME_LIMIT" and not r["ok"]
    assert r["diagnostic"]["category"] == "timeout" and r["diagnostic"]["id"] in r["message"]
    assert "minute limit" in r["message"] and b.json("/api/session")[1]["model"] is None


def test_finished_job_result_expires(server):
    srv, base = server
    srv.app.cfg.job_result_seconds = 0
    b = Browser(base)
    start_job(b)
    wait_for(b, job_done)
    time.sleep(0.05)
    code, r = b.json("/api/job")
    assert code == 410 and r["error_code"] == "JOB_EXPIRED"
    assert b.json("/api/session")[1]["model"]["phase"] == "complete"  # the model itself stays


def test_internal_error_answer_has_diagnostic_and_no_code_location(server, monkeypatch, caplog):
    def defect(*a, **kw):
        raise ValueError("cell value 98.7654321")
    monkeypatch.setattr(engine, "element_statistics", defect)
    caplog.set_level(logging.INFO)
    b = Browser(server[1])
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 500 and r["error_code"] == "INTERNAL_ERROR"
    d = r["diagnostic"]
    assert d["stage"] == "qaqc_xyz" and d["exception_type"] == "ValueError" and "location" not in d
    assert r["discovery_steps"]["steps"][-1]["key"] == "failed_stage"
    assert "location" not in r["discovery_steps"]["diagnostic"]
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert f"run diag={d['id']}" in text and "engine.py:" in text and "98.7654321" not in text
    assert f"process status=FAILED code=INTERNAL_ERROR http=500 diag={d['id']}" in text


def test_unexpected_request_error_is_json_with_a_diagnostic_id(server, monkeypatch, caplog):
    def broken(s):
        raise KeyError("x")
    monkeypatch.setattr(Handler, "_model_info", staticmethod(broken))
    caplog.set_level(logging.INFO)
    code, r = Browser(server[1]).json("/api/session")
    assert code == 500 and r["error_code"] == "INTERNAL_ERROR" and len(r["diagnostic"]["id"]) == 8
    assert r["diagnostic"]["id"] in r["message"]
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert f"request failed diag={r['diagnostic']['id']} method=GET route=/api/session exception=KeyError" in text
