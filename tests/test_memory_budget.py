"""v4.8 container memory budget: cgroup reading, thresholds, admission of a job by its estimate, the
memory watch's hard stop, and the server's answers (SYNTHETIC data, in memory, local test server)."""

from __future__ import annotations

import logging
import threading

import pytest

from ngm3d import memory
from ngm3d.engine import ProcessingError

MB = 1048576


@pytest.fixture(autouse=True)
def real_budget(monkeypatch):
    """The configured budget (512 MB instance) instead of the test session's disabled one."""
    for k in ("TARGET", "SOFT", "HARD"):
        monkeypatch.delenv(f"NGM_MEMORY_{k}_MB", raising=False)
    yield
    memory.set_probe(None)


def probe(used, limit=512.0, seq=None):
    """A probe returning `used` MB (or the next value of `seq` per call) in a container of `limit` MB."""
    it = iter(seq) if seq is not None else None

    def _p():
        u = next(it) if it is not None else used
        return {"used_mb": u, "process_rss_mb": u, "container_mb": u, "container_limit_mb": limit,
                "container_peak_mb": u, "oom_kills": 0, "source": "test"}
    return _p


# ------------------------------------------------------------------ measuring
def test_cgroup_v2_working_set_excludes_inactive_file_cache(tmp_path):
    (tmp_path / "memory.current").write_text(f"{300 * MB}\n")
    (tmp_path / "memory.max").write_text(f"{512 * MB}\n")
    (tmp_path / "memory.peak").write_text(f"{480 * MB}\n")
    (tmp_path / "memory.stat").write_text(f"anon {250 * MB}\nfile {50 * MB}\ninactive_file {40 * MB}\n")
    (tmp_path / "memory.events").write_text("low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\n")
    cg = memory.cgroup(tmp_path)
    assert cg["source"] == "cgroup2" and cg["usage_mb"] == 300.0 and cg["working_set_mb"] == 260.0
    assert cg["limit_mb"] == 512.0 and cg["peak_mb"] == 480.0 and cg["oom_kills"] == 1 and cg["anon_mb"] == 250.0


def test_cgroup_v2_without_limit_and_v1_and_none(tmp_path):
    v2 = tmp_path / "v2"
    v2.mkdir()
    (v2 / "memory.current").write_text(f"{100 * MB}")
    (v2 / "memory.max").write_text("max")
    cg = memory.cgroup(v2)
    assert cg["limit_mb"] is None and cg["working_set_mb"] == 100.0 and cg["peak_mb"] is None
    v1 = tmp_path / "v1" / "memory"
    v1.mkdir(parents=True)
    (v1 / "memory.usage_in_bytes").write_text(f"{200 * MB}")
    (v1 / "memory.limit_in_bytes").write_text(f"{1024 * MB}")
    (v1 / "memory.max_usage_in_bytes").write_text(f"{220 * MB}")
    (v1 / "memory.stat").write_text(f"total_rss {150 * MB}\ntotal_cache {50 * MB}\ntotal_inactive_file {20 * MB}\n")
    cg = memory.cgroup(tmp_path / "v1")
    assert cg["source"] == "cgroup1" and cg["working_set_mb"] == 180.0 and cg["limit_mb"] == 1024.0
    assert cg["peak_mb"] == 220.0 and cg["anon_mb"] == 150.0
    assert memory.cgroup(tmp_path / "none") is None


def test_measure_uses_the_larger_of_process_and_container(tmp_path, monkeypatch):
    (tmp_path / "memory.current").write_text(f"{400 * MB}")
    (tmp_path / "memory.max").write_text(f"{512 * MB}")
    monkeypatch.setattr(memory, "memory_mb", lambda: (250.0, 260.0))
    m = memory.measure(tmp_path)
    assert m["used_mb"] == 400.0 and m["process_rss_mb"] == 250.0 and m["container_limit_mb"] == 512.0
    monkeypatch.setattr(memory, "memory_mb", lambda: (None, None))
    assert memory.measure(tmp_path / "none")["used_mb"] is None


# ------------------------------------------------------------------ budget
def test_budget_defaults_scaling_and_env(monkeypatch):
    b = memory.budget(512.0)
    assert (b.target_mb, b.soft_mb, b.hard_mb, b.source) == (350.0, 380.0, 420.0, "config")
    b = memory.budget(1024.0)  # a larger instance: the same fractions
    assert (b.target_mb, b.soft_mb, b.hard_mb, b.source) == (700.0, 760.0, 840.0, "scaled")
    monkeypatch.setenv("NGM_MEMORY_HARD_MB", "400")
    b = memory.budget(512.0)
    assert (b.soft_mb, b.hard_mb, b.source) == (380.0, 400.0, "env")
    monkeypatch.setenv("NGM_MEMORY_HARD_MB", "300")  # never below soft
    assert memory.budget(512.0).hard_mb == 380.0
    assert memory.state(None) == "NOT_MEASURED"
    monkeypatch.delenv("NGM_MEMORY_HARD_MB")
    b = memory.budget(512.0)
    assert [memory.state(v, b) for v in (100, 360, 385, 500)] == ["OK", "ABOVE_TARGET", "SOFT_LIMIT", "HARD_LIMIT"]


def test_admission_needs_the_estimate_to_fit_not_only_current_use():
    memory.set_probe(probe(300.0))
    assert memory.admit(60, "import_job")["ok"]
    d = memory.admit(150, "terrain_job")  # 300 + 150 > 420 although 300 is far below the limit
    assert not d["ok"] and d["released"] and d["limit_mb"] == 420.0 and d["need_mb"] == 150.0
    with pytest.raises(memory.MemoryBudgetExceeded) as exc:
        memory.require(150, "terrain_job")
    assert exc.value.code == "MEMORY_BUDGET" and "was not started" in str(exc.value)
    memory.set_probe(probe(385.0))  # above soft: nothing new starts, however small
    assert not memory.admit(1, "table_file")["ok"]
    memory.set_probe(probe(None))  # not measurable (no cgroup, no RSS): not refused, reported
    d = memory.admit(500, "import_job")
    assert d["ok"] and d["state"] == "NOT_MEASURED"


def test_admission_measures_again_after_releasing_memory():
    memory.set_probe(probe(None, seq=[390.0, 300.0]))  # freed memory handed back to the OS
    d = memory.admit(60, "continue_job")
    assert d["ok"] and d["released"] and d["used_mb"] == 300.0


def test_job_estimates():
    assert memory.job_need_mb("import") == 60.0
    assert memory.job_need_mb("terrain", 857_000) == pytest.approx(30 + 0.15 * 857)
    assert memory.table_need_mb(10 * MB, ".xlsx") == 250.0 and memory.table_need_mb(10 * MB, ".csv") == 100.0
    assert memory.table_need_mb(1000, ".csv") == 4.0


# ------------------------------------------------------------------ watch
def test_watch_peak_hard_stop_and_log_lines_without_data(caplog):
    memory.set_probe(probe(None, seq=[200.0, 300.0, 430.0, 250.0]))
    w = memory.Watch(sample_seconds=1, log_seconds=1000)
    w.job_started("job1")
    w.job_stage("job1", "terrain_build")
    with caplog.at_level(logging.INFO, logger="ngm3d.memory"):
        assert w.sample()["state"] == "OK"
        assert not w.hard_reached("job1")
        w.sample()
        assert w.sample()["state"] == "HARD_LIMIT"
        assert w.hard_reached("job1")
        w.sample()
    assert w.snapshot()["peak_since_start_mb"] == 430.0
    assert w.job_finished("job1") == 430.0 and not w.hard_reached("job1")
    lines = [r.getMessage() for r in caplog.records]
    assert any("state=HARD_LIMIT" in x and "stages=terrain_build" in x for x in lines)
    assert all(x.startswith("memory state=") for x in lines)


# ------------------------------------------------------------------ server
pytest.importorskip("rasterio")
import ngm3d.engine as engine  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_jobs import job_done, start_job, wait_for  # noqa: E402
from tests.test_progressive import RASTERS, alpha_no_crs  # noqa: E402
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401
from tests.test_terrain_audit import alpha_with  # noqa: E402


@pytest.fixture
def server(start):  # noqa: F811
    srv, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    return srv, base


def test_healthz_reports_the_memory_state(server):
    memory.set_probe(probe(390.0))
    code, h = Browser(server[1]).json("/healthz")
    assert code == 200 and h["memory"]["state"] == "SOFT_LIMIT" and h["memory"]["hard_mb"] == 420.0
    # where the figure comes from (cgroup2 / cgroup1 / process) is not overwritten by the budget's origin
    assert h["memory"]["source"] == "test" and h["memory"]["budget_source"] == "config"


def test_refused_job_keeps_the_session_and_model(server):
    b = Browser(server[1])
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"], r
    memory.set_probe(probe(400.0))  # above soft: a terrain rebuild must not start
    code, r = b.post("/api/terrain", {"area": None})
    assert code == 503 and r["error_code"] == "MEMORY_BUDGET" and not r["ok"]
    assert r["memory"]["used_mb"] == 400.0 and "was not started" in r["message"]
    memory.set_probe(None)
    code, s = b.json("/api/session")
    assert code == 200 and s["authenticated"] and not s["busy"]
    assert s["model"] is not None and s["model"]["summary"]["holes_absolute_3d"] > 0
    assert b.req("/api/model")[0] == 200  # the loaded model is unchanged


def test_import_refused_before_reading_anything(server):
    b = Browser(server[1])
    memory.set_probe(probe(450.0))
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL, "async": True})
    assert code == 503 and r["error_code"] == "MEMORY_BUDGET"
    memory.set_probe(None)
    code, s = b.json("/api/session")
    assert s["model"] is None and not s["busy"]
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})  # the slot was released
    assert code == 200 and r["ok"]


@pytest.fixture
def gate(monkeypatch):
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


def test_hard_limit_stops_the_terrain_step_and_keeps_the_drillhole_model(start, gate):  # noqa: F811
    # v5.2: the drillhole model comes before the terrain while the collar CRS waits for the user
    srv, base = start(DEMO, connector_factory=lambda s: alpha_no_crs(RASTERS))
    b = Browser(base)
    start_job(b)
    wait_for(b, lambda p: p.get("phase") == "drillholes")
    memory.set_probe(probe(430.0))
    srv.app.memory.sample()  # the watch sees the hard limit
    wait_for(b, job_done)
    memory.set_probe(None)
    code, j = b.json("/api/job")
    res = j["result"]
    assert res["ok"] and "memory reached its limit" in res["message"]
    assert res["model"]["summary"]["terrain_status"] == "CANCELLED"
    assert b.json("/api/session")[1]["model"]["summary"]["holes_absolute_3d"] > 0


def test_v52_hard_limit_in_the_dem_stage_stops_the_run_and_keeps_the_session(server, gate):
    """With a stated collar CRS the DEM is read before pXRF: a hard memory stop there ends the run (no model yet)
    with MEMORY_BUDGET - the session (and any earlier model) stays, and the stage that stopped is named."""
    srv, base = server
    b = Browser(base)
    start_job(b)
    wait_for(b, lambda p: any(x["key"] == "dem" and x["state"] == "RUNNING"
                              for x in (p.get("run_stages") or {}).get("stages", [])))
    memory.set_probe(probe(430.0))
    srv.app.memory.sample()
    p = wait_for(b, job_done)
    memory.set_probe(None)
    code, j = b.json("/api/job")
    res = j["result"]
    assert not res["ok"] and res["error_code"] == "MEMORY_BUDGET"
    rs = {x["key"]: x for x in p["run_stages"]["stages"]}
    assert rs["dem"]["state"] == "FAILED" and rs["validation"]["state"] == "FAILED"
    assert rs["pxrf"]["state"] == "BLOCKED" and rs["pxrf"]["reason"]
    code, s = b.json("/api/session")
    assert code == 200 and not s["busy"]
