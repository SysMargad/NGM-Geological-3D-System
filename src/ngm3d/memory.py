"""Container memory budget (v4.8).

Production evidence (v4.7): a run finished at 389.5 MB resident with a 495.9 MB peak on a 512 MB
instance, and the instance restarted three minutes later. The budget below is measured on the
CONTAINER (cgroup: everything the instance is charged for - Python objects, NumPy arrays, GDAL
blocks, HTTP buffers, allocator fragmentation), not only on Python allocations or this process's RSS.

Thresholds (config `memory`, env NGM_MEMORY_TARGET_MB / NGM_MEMORY_SOFT_MB / NGM_MEMORY_HARD_MB):
    target  normal operation should stay below it (reported; no action)
    soft    no new table file, job or terrain read starts above it (deferred / reported)
    hard    an expensive allocation never starts if it would end above it; a running job is stopped
            with MEMORY_BUDGET when the container reaches it (the drillhole model already shown is kept)
A large allocation is admitted only with an ESTIMATE of what it needs (`admit(need_mb)`), never
merely because the current use is below the limit. Nothing here stores or logs any data.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import config
from .util import memory_mb, release_memory

log = logging.getLogger("ngm3d.memory")

CGROUP_ROOT = "/sys/fs/cgroup"
STATES = ("NOT_MEASURED", "OK", "ABOVE_TARGET", "SOFT_LIMIT", "HARD_LIMIT")
_UNLIMITED = 1 << 60


class MemoryBudgetExceeded(RuntimeError):
    """An allocation was not started (or a job was stopped) to keep the instance alive."""

    code = "MEMORY_BUDGET"

    def __init__(self, decision: dict[str, Any]):
        self.decision = decision
        super().__init__(describe(decision))


@dataclass(frozen=True)
class Budget:
    target_mb: float
    soft_mb: float
    hard_mb: float
    container_limit_mb: float | None
    source: str  # "config" | "env" | "scaled"

    def as_dict(self) -> dict[str, Any]:
        return {"target_mb": self.target_mb, "soft_mb": self.soft_mb, "hard_mb": self.hard_mb,
                "container_limit_mb": self.container_limit_mb, "budget_source": self.source}


# ----------------------------------------------------------------------------- measuring
def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _int(text: str | None) -> int | None:
    if text is None or text == "max":
        return None
    try:
        return int(text.split()[0])
    except (ValueError, IndexError):
        return None


def _stat(text: str | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            out[parts[0]] = int(parts[1])
    return out


def cgroup(root: str | os.PathLike = CGROUP_ROOT) -> dict[str, Any] | None:
    """Memory of this container from its cgroup (v2, else v1); None where there is none (Windows, macOS).
    `working_set_mb` = usage minus inactive file cache: what the kernel cannot simply drop - the
    figure an out-of-memory kill is decided on (like `docker stats` and Kubernetes)."""
    r = Path(root)
    mb = 1048576.0
    cur = _int(_read(r / "memory.current"))
    if cur is not None:  # cgroup v2
        st = _stat(_read(r / "memory.stat"))
        lim = _int(_read(r / "memory.max"))
        peak = _int(_read(r / "memory.peak"))
        ev = _stat(_read(r / "memory.events"))
        inactive = st.get("inactive_file", 0)
        return {"source": "cgroup2", "usage_mb": round(cur / mb, 1),
                "working_set_mb": round(max(0, cur - inactive) / mb, 1),
                "limit_mb": round(lim / mb, 1) if lim and lim < _UNLIMITED else None,
                "peak_mb": round(peak / mb, 1) if peak is not None else None,
                "anon_mb": round(st.get("anon", 0) / mb, 1), "file_mb": round(st.get("file", 0) / mb, 1),
                "oom_kills": ev.get("oom_kill"), "oom_events": ev.get("oom")}
    v1 = r / "memory"
    cur = _int(_read(v1 / "memory.usage_in_bytes"))
    if cur is not None:
        st = _stat(_read(v1 / "memory.stat"))
        lim = _int(_read(v1 / "memory.limit_in_bytes"))
        peak = _int(_read(v1 / "memory.max_usage_in_bytes"))
        inactive = st.get("total_inactive_file", st.get("inactive_file", 0))
        return {"source": "cgroup1", "usage_mb": round(cur / mb, 1),
                "working_set_mb": round(max(0, cur - inactive) / mb, 1),
                "limit_mb": round(lim / mb, 1) if lim and lim < _UNLIMITED else None,
                "peak_mb": round(peak / mb, 1) if peak is not None else None,
                "anon_mb": round(st.get("total_rss", st.get("rss", 0)) / mb, 1),
                "file_mb": round(st.get("total_cache", st.get("cache", 0)) / mb, 1),
                "oom_kills": _stat(_read(v1 / "memory.oom_control")).get("oom_kill"), "oom_events": None}
    return None


def measure(root: str | os.PathLike = CGROUP_ROOT) -> dict[str, Any]:
    """Current memory: `used_mb` = the larger of this process's RSS and the container working set
    (None where neither can be measured)."""
    rss, peak = memory_mb()
    cg = cgroup(root)
    ws = cg["working_set_mb"] if cg else None
    used = max([v for v in (rss, ws) if v is not None], default=None)
    return {"used_mb": used, "process_rss_mb": rss, "process_peak_mb": peak,
            "container_mb": ws, "container_usage_mb": cg["usage_mb"] if cg else None,
            "container_peak_mb": cg["peak_mb"] if cg else None,
            "container_limit_mb": cg["limit_mb"] if cg else None,
            "anon_mb": cg["anon_mb"] if cg else None, "file_cache_mb": cg["file_mb"] if cg else None,
            "oom_kills": cg["oom_kills"] if cg else None, "source": cg["source"] if cg else "process"}


# A replaceable probe (tests): returns measure()-like dicts.
_probe: Callable[[], dict[str, Any]] = measure


def set_probe(fn: Callable[[], dict[str, Any]] | None) -> None:
    global _probe
    _probe = fn or measure


def current() -> dict[str, Any]:
    return _probe()


def used_mb() -> float | None:
    return current().get("used_mb")


# ----------------------------------------------------------------------------- budget
def _env_mb(name: str) -> float | None:
    v = os.environ.get(name, "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def budget(container_limit_mb: float | None = None) -> Budget:
    """Thresholds in MB. The configured values are for a 512 MB instance; when the container limit is
    known and different (e.g. a larger paid instance) they scale with it - unless set by env."""
    c = config.system().get("memory", {}) or {}
    t, s, h = (float(c.get("target_mb", 350)), float(c.get("soft_mb", 380)), float(c.get("hard_mb", 420)))
    base = float(c.get("reference_limit_mb", 512))
    lim = container_limit_mb if container_limit_mb is not None else current().get("container_limit_mb")
    source = "config"
    if lim and c.get("scale_with_limit", True) and abs(lim - base) > 1:
        f = lim / base
        t, s, h = round(t * f, 1), round(s * f, 1), round(h * f, 1)
        source = "scaled"
    env = {k: _env_mb(f"NGM_MEMORY_{k.upper()}_MB") for k in ("target", "soft", "hard")}
    if any(v is not None for v in env.values()):
        t, s, h = env["target"] or t, env["soft"] or s, env["hard"] or h
        source = "env"
    s, h = max(s, t), max(h, max(s, t))
    return Budget(t, s, h, lim, source)


def state(used: float | None, b: Budget | None = None) -> str:
    if used is None:
        return "NOT_MEASURED"
    b = b or budget()
    return ("HARD_LIMIT" if used >= b.hard_mb else "SOFT_LIMIT" if used >= b.soft_mb else
            "ABOVE_TARGET" if used >= b.target_mb else "OK")


def admit(need_mb: float, what: str, *, limit: str = "hard") -> dict[str, Any]:
    """May an allocation of about `need_mb` start? It is admitted when current use plus the estimate
    stays within the hard limit and current use is below the soft limit (`limit="soft"`: the estimate
    must also end below soft). Freed memory is handed back to the OS before refusing."""
    m = current()
    b = budget(m.get("container_limit_mb"))
    used = m.get("used_mb")
    cap = b.hard_mb if limit == "hard" else b.soft_mb
    d: dict[str, Any] = {"ok": True, "what": what, "need_mb": round(float(need_mb), 1), "used_mb": used,
                         "limit": limit, "limit_mb": cap, **b.as_dict(), "state": state(used, b)}
    if used is None:
        d["state"] = "NOT_MEASURED"
        return d
    if used + need_mb <= cap and used < b.soft_mb:
        return d
    release_memory()
    m = current()
    used = m.get("used_mb")
    d.update(used_mb=used, state=state(used, b), released=True)
    if used is not None and (used + need_mb > cap or used >= b.soft_mb):
        d["ok"] = False
    return d


def require(need_mb: float, what: str, *, limit: str = "hard") -> dict[str, Any]:
    d = admit(need_mb, what, limit=limit)
    if not d["ok"]:
        log.warning("memory budget refused what=%s need_mb=%s used_mb=%s limit_mb=%s", what, d["need_mb"],
                    d["used_mb"], d["limit_mb"])
        raise MemoryBudgetExceeded(d)
    return d


def describe(d: dict[str, Any]) -> str:
    """User-facing text of a refusal (counts only)."""
    what = {"job": "the processing job", "table_file": "the next table file", "terrain": "the terrain grids",
            "terrain_job": "the terrain step", "continue_job": "Continue processing", "import_job": "the import",
            "running_job": "the running job"}.get(d.get("what", ""), d.get("what", "the step"))
    return (f"{what[0].upper() + what[1:]} was not started to keep the server alive: memory in use "
            f"{d.get('used_mb')} MB, about {d.get('need_mb')} MB more needed, limit {d.get('limit_mb')} MB "
            f"(instance {d.get('container_limit_mb') or 'unknown'} MB). The loaded model is unchanged. "
            "Wait a minute and retry, clear other sessions, or process fewer holes at a time.")


# ----------------------------------------------------------------------------- watch
class Watch:
    """Samples container memory in a background thread while the server runs: keeps the peak per job,
    writes one log line when the state changes and every `log_seconds` while a job runs (event codes
    and numbers only), and tells a running job to stop at its next step when the hard limit is reached.
    The samples are the evidence of an out-of-memory restart: the last lines before it show the rise."""

    def __init__(self, sample_seconds: float | None = None, log_seconds: float | None = None):
        c = config.system().get("memory", {}) or {}
        self.sample_seconds = float(sample_seconds or c.get("sample_seconds", 2))
        self.log_seconds = float(log_seconds or c.get("log_seconds", 30))
        self.lock = threading.Lock()
        self.last: dict[str, Any] = {}
        self.peak_mb: float | None = None  # since start
        self.job_peak: dict[str, float] = {}  # job id -> peak used MB
        self.jobs: dict[str, str] = {}  # running job id -> stage
        self.hard_hit: set[str] = set()  # jobs that saw the hard limit
        self._state = "NOT_MEASURED"
        self._last_log = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "Watch":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="memory-watch", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.sample_seconds):
            try:
                self.sample()
            except Exception as exc:  # never let the watch end the server
                log.warning("memory watch failed exception=%s", type(exc).__name__)

    def sample(self) -> dict[str, Any]:
        m = current()
        b = budget(m.get("container_limit_mb"))
        used = m.get("used_mb")
        st = state(used, b)
        now = time.monotonic()
        with self.lock:
            self.last = {**m, "state": st, "at": time.time(), **{k: v for k, v in b.as_dict().items()}}
            if used is not None:
                self.peak_mb = used if self.peak_mb is None else max(self.peak_mb, used)
                for j in self.jobs:
                    self.job_peak[j] = max(self.job_peak.get(j, 0.0), used)
                    if st == "HARD_LIMIT":
                        self.hard_hit.add(j)
            changed = st != self._state
            self._state = st
            running = dict(self.jobs)
        if changed or (running and now - self._last_log >= self.log_seconds):
            self._last_log = now
            log.info("memory state=%s used_mb=%s rss_mb=%s container_mb=%s limit_mb=%s soft_mb=%s hard_mb=%s "
                     "jobs=%s stages=%s", st, used, m.get("process_rss_mb"), m.get("container_mb"),
                     m.get("container_limit_mb"), b.soft_mb, b.hard_mb, ",".join(running) or "-",
                     ",".join(sorted(set(running.values()))) or "-")
        return self.last

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            out = dict(self.last)
            out["peak_since_start_mb"] = self.peak_mb
            out["running_jobs"] = len(self.jobs)
        if not out.get("state"):
            out = {**self.sample(), "peak_since_start_mb": self.peak_mb, "running_jobs": len(self.jobs)}
        return out

    # job bookkeeping
    def job_started(self, job_id: str) -> None:
        with self.lock:
            self.jobs[job_id] = "-"
            self.job_peak[job_id] = self.last.get("used_mb") or 0.0
            self.hard_hit.discard(job_id)

    def job_stage(self, job_id: str, stage: str) -> None:
        with self.lock:
            if job_id in self.jobs:
                self.jobs[job_id] = stage

    def hard_reached(self, job_id: str) -> bool:
        with self.lock:
            return job_id in self.hard_hit

    def job_finished(self, job_id: str) -> float | None:
        with self.lock:
            self.jobs.pop(job_id, None)
            self.hard_hit.discard(job_id)
            return self.job_peak.pop(job_id, None)


def job_need_mb(kind: str, value_rows: int = 0) -> float:
    """Estimated extra memory of a job (config `memory`): an import grows file by file (each file is
    admitted on its own); terrain / Continue rebuild the model from the session's packed tables."""
    c = config.system().get("memory", {}) or {}
    if kind == "import":
        return float(c.get("import_job_mb", 60))
    if kind == "terrain_area":  # v5.0: an area's terrain added to the loaded model (no drillhole rebuild)
        return float(c.get("terrain_area_job_mb", 80))
    return float(c.get("rebuild_base_mb", 30)) + float(c.get("rebuild_mb_per_1000_values", 0.15)) * value_rows / 1000


def table_need_mb(size_bytes: int | None, extension: str) -> float:
    """Estimated transient memory of reading one table file (parsed cells as Python objects): measured
    about 5x the xlsx size kept after reading and up to ~25x while a workbook is parsed."""
    mb = (size_bytes or 0) / 1048576
    factor = 25.0 if extension in (".xlsx", ".xlsm", ".xls", ".gsheet") else 10.0
    return max(4.0, mb * factor)
