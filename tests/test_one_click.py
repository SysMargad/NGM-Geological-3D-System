"""v5.0 one-click workflow: ONE Generate runs every step in one coordinated server job - the next batches of
table files (never a file twice), a collar CRS confirmed meanwhile, an unfinished terrain stage - bounded by
batches, retries and the run's time limit; a batch that reads nothing new ends the run (SYNTHETIC data, in
memory, local test server)."""

from __future__ import annotations

import time

import pytest

pytest.importorskip("rasterio")

import ngm3d.engine as engine  # noqa: E402
from ngm3d import config  # noqa: E402
from ngm3d.dashboard import server as srv_mod  # noqa: E402
from ngm3d.engine import ProcessRequest, StageClock, continue_update, process  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_progressive import RASTERS  # noqa: E402
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401
from tests.test_source_selection import GAMMA_URL, _record_fetches, gamma  # noqa: E402
from tests.test_terrain_audit import alpha_with  # noqa: E402


def _batches_of(monkeypatch, n_files: int, batches_that_read: int | None = None):
    """Every read stage (one StageClock per step) stops after `n_files` files; after `batches_that_read`
    steps nothing more is read (a batch that makes no progress)."""
    real = StageClock.expired
    clocks = {"n": 0}

    def expired(self):
        if self.stage == "read_tables":
            if not hasattr(self, "_reads"):
                self._reads = 0
                clocks["n"] += 1
            self._reads += 1
            if batches_that_read is not None and clocks["n"] > batches_that_read:
                return True
            return self._reads > n_files
        return real(self)
    monkeypatch.setattr(StageClock, "expired", expired)


def _auto(monkeypatch, **kw):
    cfg = {**config.auto_settings(), **kw}
    monkeypatch.setattr(config, "auto_settings", lambda: dict(cfg))


def generate(b: Browser, url: str, seconds: float = 120) -> dict:
    """The page's single action: Generate (a background job) - then only waiting, never another click."""
    code, r = b.post("/api/process", {"source_url": url, "async": True})
    assert code == 202 and r["accepted"], r
    versions = set()
    end = time.time() + seconds
    while time.time() < end:
        code, p = b.json("/api/progress")
        versions.add(p.get("model_version"))
        if (p.get("job") or {}).get("state") == "done":
            code, j = b.json("/api/job")
            return {"http": j["http_status"], **j["result"], "_versions": versions}
        time.sleep(0.05)
    raise AssertionError("the run did not end")


def test_one_generate_reads_every_batch_without_continue(start, monkeypatch):
    con = gamma()
    fetched = _record_fetches(con)
    _, base = start(DEMO, connector_factory=lambda s: con)
    _batches_of(monkeypatch, 2)  # 9 table files: several batches
    r = generate(Browser(base), GAMMA_URL)
    assert r["ok"], r.get("message")
    auto = r["auto"]
    assert auto["batches"] >= 3 and auto["files_waiting"] == 0 and auto["stopped"] is None
    assert [s["kind"] for s in auto["steps"]][0] == "import" and {s["kind"] for s in auto["steps"][1:]} == {"continue"}
    assert r["model"]["files_waiting"] == 0 and r["model"]["summary"]["holes_absolute_3d"] == 3
    assert "B" not in r["model"]["summary"]["incomplete_stages"]
    assert len(fetched) == len(set(fetched)), "a table file was read twice"
    # every batch with a model published it while the run went on (the page redraws it)
    assert max(v for v in r["_versions"] if v is not None) >= sum(1 for s in auto["steps"] if s["ok"])


def test_one_click_equals_the_unbatched_result(start, monkeypatch):
    whole = process(gamma(), ProcessRequest(source_url=GAMMA_URL))
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    _batches_of(monkeypatch, 1)
    r = generate(Browser(base), GAMMA_URL)
    assert r["ok"] and r["auto"]["files_waiting"] == 0
    s = r["model"]["summary"]
    for k in ("readings", "holes_with_pxrf", "holes_absolute_3d", "holes_relative_only"):
        assert s.get(k) == whole.summary.get(k), k  # no reading lost or duplicated by batching


def test_a_batch_that_reads_nothing_ends_the_run(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    _batches_of(monkeypatch, 3, batches_that_read=1)
    r = generate(Browser(base), GAMMA_URL)
    auto = r["auto"]
    assert auto["stopped"]["reason"] == "NO_PROGRESS" and auto["batches"] == 1  # one try, then it stops
    assert auto["files_waiting"] > 0
    if r["ok"]:  # the first batch's model is kept and the rest can be read from Advanced options
        assert r["model"]["files_waiting"] == auto["files_waiting"]


def test_batches_are_bounded_and_continue_stays_available(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    _auto(monkeypatch, max_batches=1)
    _batches_of(monkeypatch, 2)
    b = Browser(base)
    r = generate(b, GAMMA_URL)
    assert r["auto"]["batches"] == 1 and r["auto"]["stopped"]["reason"] == "MAX_BATCHES"
    waiting = r["auto"]["files_waiting"]
    assert waiting > 0
    monkeypatch.undo()
    code, c = b.post("/api/continue")  # Advanced options -> Continue: exceptional recovery, nothing re-read
    assert code == 200 and c["ok"] and c["model"]["files_waiting"] == 0


def test_run_time_limit_ends_the_follow_ups(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    _auto(monkeypatch, run_minutes=0.0)
    _batches_of(monkeypatch, 2)
    r = generate(Browser(base), GAMMA_URL)
    assert r["auto"]["stopped"]["reason"] == "RUN_TIME_LIMIT" and r["auto"]["batches"] == 0


def test_without_the_coordinator_one_step_per_click(start, monkeypatch):
    monkeypatch.setenv("NGM_AUTO_CONTINUE", "0")
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    _batches_of(monkeypatch, 2)
    r = generate(Browser(base), GAMMA_URL)
    assert "auto" not in r and (r.get("files_waiting") or (r.get("model") or {}).get("files_waiting"))


def test_crs_confirmed_between_steps_is_applied_by_the_same_run(start, monkeypatch):
    """The compact CRS prompt answered while the run goes on (collar table without a stated CRS): applied by a
    follow-up step of the same run - without another Generate."""
    from tests.fixtures import workload as wl
    _, base = start(DEMO, connector_factory=lambda s: wl.connector(None, n_holes=6))
    real = srv_mod.Job._next_step
    calls = {"n": 0}

    def answered(self, result):
        calls["n"] += 1
        if calls["n"] == 1:
            assert self.s.model.geo_context["crs"]["status"] == "UNKNOWN"
            self.s.pending_crs = {"epsg": wl.EPSG, "confirmed_by": "test"}  # the user's confirmation
        return real(self, result)
    monkeypatch.setattr(srv_mod.Job, "_next_step", answered)
    b = Browser(base)
    r = generate(b, wl.URL)
    assert r["ok"], r.get("message")
    crs = r["model"]["crs"]
    assert crs["status"] == "CONFIRMED_BY_USER" and crs["epsg"] == wl.EPSG
    assert r["auto"]["crs_steps"] == 1 and [s["kind"] for s in r["auto"]["steps"]] == ["import", "terrain"]
    sess = b.json("/api/session")[1]
    assert not sess.get("pending_crs") and sess["mapping"]["crs"]["epsg"] == wl.EPSG  # kept for Refresh


def test_crs_equal_to_the_models_is_not_rebuilt(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    real = srv_mod.Job._next_step

    def answered(self, result):
        self.s.pending_crs = dict(self.s.model.geo_context["crs"], confirmed_by="test")  # same as stated
        return real(self, result)
    monkeypatch.setattr(srv_mod.Job, "_next_step", answered)
    b = Browser(base)
    r = generate(b, syn.ALPHA_URL)
    assert r["ok"] and r["auto"]["crs_steps"] == 0 and not b.json("/api/session")[1].get("pending_crs")


def test_crs_confirmed_during_a_batch_is_applied_to_that_batch(monkeypatch):
    calls = {"n": 0}
    real = StageClock.expired

    def expired(self):
        if self.stage == "read_tables":
            calls["n"] += 1
            return calls["n"] > 5
        return real(self)
    monkeypatch.setattr(StageClock, "expired", expired)
    first = process(gamma(), ProcessRequest(source_url=GAMMA_URL), retain=True)
    assert first.ok and first.retained is not None and engine.files_waiting(first.retained) > 0
    monkeypatch.undo()
    res = continue_update(gamma(), first.retained, crs_provider=lambda: {"epsg": 32647, "confirmed_by": "test"})
    assert res.ok and res.geo_context["crs"]["status"] == "CONFIRMED_BY_USER" and res.geo_context["crs"]["epsg"] == 32647


def test_unfinished_terrain_is_retried_once_in_the_same_run(start, monkeypatch):
    budgets = engine.stage_budgets()
    calls = {"n": 0}

    def first_without_time():  # the import's clock leaves no time for terrain; the retry's clock does
        calls["n"] += 1
        return {**budgets, "min_terrain_s": 1e9} if calls["n"] == 1 else dict(budgets)
    monkeypatch.setattr(engine, "stage_budgets", first_without_time)
    _, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    r = generate(Browser(base), syn.ALPHA_URL)
    assert r["ok"], r.get("message")
    kinds = [s["kind"] for s in r["auto"]["steps"]]
    assert kinds == ["import", "terrain"] and r["auto"]["terrain_retries"] == 1
    assert r["model"]["summary"]["terrain_status"] in ("READY", "PARTIAL")


def test_terrain_retry_is_bounded(start, monkeypatch):
    budgets = engine.stage_budgets()
    monkeypatch.setattr(engine, "stage_budgets", lambda: {**budgets, "min_terrain_s": 1e9})
    _, base = start(DEMO, connector_factory=lambda s: alpha_with(RASTERS))
    r = generate(Browser(base), syn.ALPHA_URL)
    assert r["ok"] and r["auto"]["terrain_retries"] == 1  # tried once more, then the run ends
    assert [s["kind"] for s in r["auto"]["steps"]] == ["import", "terrain"]
