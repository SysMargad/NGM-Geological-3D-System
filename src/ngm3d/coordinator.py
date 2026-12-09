"""v5.2 processing coordinator: the eight user-visible stages of one Generate and their actual states.

The page shows these stages in their dependency order. Each state comes from the backend as it runs; no
step is mapped to a stage it does not belong to. Engine steps report into `RunStages.step()`, and the
engine marks each stage's outcome with `done()`. A stage the engine is still working on stays RUNNING.
DEM and orthophoto are processed together by the terrain builder (`hold`), so both can be RUNNING at once;
the page shows that as concurrent work, never as finished. The run's last stage (validation) is
COMPLETED / PARTIAL / FAILED only when every scheduled step has ended.

The tracker holds counts, codes and durations only. It never holds data values, names or IDs."""

from __future__ import annotations

import threading
import time
from typing import Any

# dependency order (the order of the progress list)
STAGES8 = ("discovery", "collars", "dem", "ortho", "geometry", "pxrf", "unified", "validation")
STATES = ("PENDING", "RUNNING", "COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "SKIPPED")
FINAL = ("COMPLETED", "PARTIAL", "BLOCKED", "FAILED", "SKIPPED")

# engine step -> stage (every engine step belongs to exactly one stage)
STEP_STAGE = {
    "validate_url": "discovery", "verify_access": "discovery", "discover_drillholes": "discovery",
    "terrain_search": "discovery", "dem_repository": "discovery",
    "read_collars": "collars", "normalise_collars": "collars",
    "terrain_inspect": "dem", "terrain_elevations": "dem", "terrain_dem": "dem",
    "terrain_ortho": "ortho",
    "build_geometry": "geometry",
    "read_tables": "pxrf", "normalise": "pxrf", "qaqc_xyz": "pxrf",
    "build_model": "unified", "terrain_model": "unified",
    "validate_run": "validation",
}


class RunStages:
    """Stage states of one coordinated run (one Generate, possibly several engine steps). Thread-safe:
    the engine thread writes, the progress API reads `snapshot()`."""

    def __init__(self, memory=None) -> None:
        self._lock = threading.Lock()
        self.t0 = time.time()
        self.memory = memory  # callable -> {"used_mb", "peak_mb", ...} (server memory watch), optional
        self.rec: dict[str, dict[str, Any]] = {
            k: {"key": k, "state": "PENDING", "seconds": 0.0, "started": None, "ended": None, "detail": None,
                "step": None, "reason": "", "files_done": None, "files_total": None, "batch": None, "runs": 0,
                "info": {}, "seq": None, "prev": None}
            for k in STAGES8}
        self.held: set[str] = set()
        self.current: str | None = None
        self.op: str | None = None
        self.batch = 1
        self._seq = 0
        self.errors: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ writes (engine thread)
    def _start(self, key: str) -> None:
        r = self.rec[key]
        if r["state"] != "RUNNING":
            # a stage that runs again (next batch, terrain retry) keeps its last outcome until it is marked again
            if r["state"] in FINAL:
                r["prev"] = (r["state"], r["reason"])
            r["state"], r["started"], r["ended"] = "RUNNING", time.time(), None
            r["runs"] += 1
            r["reason"] = ""
            if r["seq"] is None:
                self._seq += 1
                r["seq"] = self._seq

    def _stop(self, key: str, state: str) -> None:
        r = self.rec[key]
        if r["state"] == "RUNNING" and r["started"] is not None:
            r["seconds"] = round(r["seconds"] + time.time() - r["started"], 2)
        r["state"], r["ended"] = state, time.time()

    def _auto_end(self, key: str) -> None:
        """A running stage that was not marked has ended: its previous outcome if it ran before, else COMPLETED."""
        prev = self.rec[key].get("prev")
        self._stop(key, prev[0] if prev else "COMPLETED")
        if prev:
            self.rec[key]["reason"] = prev[1]
        self.rec[key]["prev"] = None

    def step(self, name: str, detail: str | None = None) -> None:
        """An engine step started (or reported progress). A running stage that is not held and is not the
        step's stage has ended: it gets COMPLETED unless the engine marked it already."""
        key = STEP_STAGE.get(name)
        with self._lock:
            self.op = name
            if key is None:
                if self.current:
                    self.rec[self.current]["detail"] = detail
                return
            for k, r in self.rec.items():
                if k != key and r["state"] == "RUNNING" and k not in self.held:
                    if k == "validation":  # a follow-up step started: the final check waits for it
                        self._stop(k, "PENDING")
                        r["reason"] = "waiting for the next step of this run"
                    else:
                        self._auto_end(k)
            self._start(key)
            r = self.rec[key]
            r["detail"], r["step"] = detail, name
            if key == "pxrf":
                r["batch"] = self.batch
            self.current = key

    def hold(self, *keys: str) -> None:
        """Stages worked on together (DEM + orthophoto in the terrain builder): RUNNING until marked."""
        with self._lock:
            for k in keys:
                self.held.add(k)
                self._start(k)

    def wait(self, key: str, reason: str) -> None:
        """A stage that cannot start yet: PENDING with what it waits for (e.g. the collar CRS)."""
        with self._lock:
            r = self.rec[key]
            if r["state"] == "RUNNING":
                self._stop(key, "PENDING")
            elif r["state"] not in FINAL:
                r["state"] = "PENDING"
            else:
                r["prev"] = (r["state"], r["reason"])
                r["state"] = "PENDING"
            r["reason"] = str(reason or "")[:400]
            self.held.discard(key)

    def release(self, *keys: str) -> None:
        with self._lock:
            self.held.difference_update(keys)

    def done(self, key: str, state: str, reason: str = "", **info: Any) -> None:
        """The engine's outcome of a stage: COMPLETED, PARTIAL, BLOCKED, FAILED or SKIPPED, with the reason
        (required for every state except COMPLETED) and counts."""
        if state not in FINAL:
            raise ValueError(state)
        with self._lock:
            self.held.discard(key)
            r = self.rec[key]
            if r["seq"] is None:
                self._seq += 1
                r["seq"] = self._seq
            self._stop(key, state)
            r["prev"] = None
            r["reason"] = str(reason or "")[:400]
            if info:
                r["info"] = {**r["info"], **info}
            if state == "FAILED":
                self.errors.append({"stage": key, "reason": r["reason"]})
            if self.current == key:
                self.current = None

    def info(self, key: str, **info: Any) -> None:
        with self._lock:
            self.rec[key]["info"] = {**self.rec[key]["info"], **info}

    def files(self, key: str, done: int | None, total: int | None) -> None:
        with self._lock:
            r = self.rec[key]
            r["files_done"], r["files_total"] = done, total

    def next_batch(self) -> None:
        with self._lock:
            self.batch += 1

    def state(self, key: str) -> str:
        with self._lock:
            return self.rec[key]["state"]

    def finished(self) -> bool:
        """Every stage has a final state (nothing PENDING or RUNNING)."""
        with self._lock:
            return all(r["state"] in FINAL for r in self.rec.values())

    def close_running(self, state: str = "COMPLETED") -> None:
        """At the end of an engine step: a stage still running (and not held) has ended."""
        with self._lock:
            for k, r in self.rec.items():
                if r["state"] == "RUNNING" and k not in self.held and k != "validation":
                    if state == "COMPLETED":
                        self._auto_end(k)
                    else:
                        self._stop(k, state)

    # ------------------------------------------------------------------ reads (progress API)
    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            out = []
            for k in STAGES8:
                r = self.rec[k]
                secs = r["seconds"] + (now - r["started"] if r["state"] == "RUNNING" and r["started"] else 0.0)
                out.append({"key": k, "state": r["state"], "seconds": round(secs, 1), "detail": r["detail"],
                            "step": r["step"], "reason": r["reason"], "files_done": r["files_done"],
                            "files_total": r["files_total"], "batch": r["batch"], "runs": r["runs"],
                            "info": dict(r["info"]), "order": r["seq"]})
            running = [x["key"] for x in out if x["state"] == "RUNNING"]
            snap = {"stages": out, "elapsed_s": round(now - self.t0, 1), "current": self.current,
                    "operation": self.op, "concurrent": running if len(running) > 1 else [],
                    "batch": self.batch, "errors": list(self.errors[-5:]),
                    "finished": all(x["state"] in FINAL for x in out)}
        if self.memory is not None:
            try:
                m = self.memory() or {}
                snap["memory"] = {k: m.get(k) for k in ("used_mb", "peak_mb", "soft_mb", "hard_mb", "state")
                                  if k in m}
            except Exception:  # noqa: BLE001 - a memory reading never breaks the progress view
                pass
        return snap


def outcome_state(run_status: str | None) -> str:
    """The validation stage's state from the run status."""
    rs = str(run_status or "")
    if rs == "COMPLETE_SUCCESS":
        return "COMPLETED"
    if rs.startswith("PARTIAL_SUCCESS"):
        return "PARTIAL"
    return "FAILED"
