"""v5.4 IP 3D inversion grids for a dashboard session (memory only).

After a drillhole model is ready the page asks for the grids (`scan`): the geophysics folders the discovery plan
noted are listed (bounded) and each 3D grid file is inspected with two ranged reads. A grid whose extent lies at the
drillholes can be loaded (`load`): streamed in ranged chunks, cells inside the lateral / DOI masks kept in session
memory as compact arrays, released with the session. One scan or load at a time per session; it holds the session
lock and a server job slot like any processing step, and starts only after memory admission (an estimate).
Nothing is written anywhere; folder and file IDs never leave the server (entries are addressed by a short key).
"""
from __future__ import annotations

import gzip
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .. import memory as memwatch
from ..connectors.base import SourceAccessError
from ..geophysics import ip_grid
from ..util import release_memory, scrub_secrets

log = logging.getLogger("ngm3d.ip")


@dataclass
class IpState:
    sig: tuple = ()
    state: str = "idle"  # idle | scanning | loading | ready | error
    entries: list[dict[str, Any]] = field(default_factory=list)
    files: dict[str, Any] = field(default_factory=dict, repr=False)  # key -> SourceFile (server memory only)
    metas: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    grids: dict[str, Any] = field(default_factory=dict, repr=False)  # key -> ip_grid.Grid
    scan: dict[str, Any] | None = None
    working: str | None = None
    error: dict[str, Any] | None = None
    version: int = 0
    scanned_at: float | None = None

    def entry(self, key: str) -> dict[str, Any] | None:
        return next((e for e in self.entries if e["key"] == key), None)


def _seed(s) -> dict[str, Any]:
    m = s.model
    return dict(getattr(m, "ip_seed", None) or {}) if m is not None else {}


def _sig(seed: dict[str, Any]) -> tuple:
    return (tuple(fid for fid, _ in seed.get("folders") or []), tuple(f.file_id for f in seed.get("files") or []))


def state_of(s) -> IpState:
    """The session's IP state, reset when the model's source changes (another folder was generated)."""
    st = getattr(s, "ip", None)
    sig = _sig(_seed(s))
    if st is None or st.sig != sig:
        st = IpState(sig=sig)
        s.ip = st
    return st


def _holes(s) -> list[dict[str, Any]]:
    geo = getattr(s.model, "geo_context", None) or {}
    return [h for h in geo.get("holes") or [] if h.get("mode") == "abs" and h.get("e") is not None]


def public(s) -> dict[str, Any]:
    """What the page sees (paths and names inside the project folder; never IDs)."""
    if s.model is None or not s.model.ok:
        return {"state": "no_model", "entries": []}
    st = state_of(s)
    seed = _seed(s)
    c = ip_grid.cfg()
    return {"state": st.state, "working": st.working, "error": st.error, "version": st.version,
            "entries": st.entries, "scan": st.scan, "folders": [p for _, p in seed.get("folders") or []][:50],
            "plan_mode": seed.get("mode"), "auto_load_max": int(c["auto_load_max"]),
            "max_loaded": int(c.get("max_loaded") or 3), "loaded": sorted(st.grids)}


def start(app, s, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """POST /api/ip {action: scan | load | unload, key}."""
    if s.model is None or not s.model.ok:
        return 409, {"ok": False, "error_code": "NOTHING_LOADED", "message": "No drillhole model is loaded."}
    st = state_of(s)
    action = body.get("action")
    key = str(body.get("key") or "")[:20]
    if action == "unload":
        if st.grids.pop(key, None) is not None:
            e = st.entry(key)
            if e:
                e["state"] = "available"
            st.version += 1
            release_memory()
        return 200, {"ok": True, **public(s)}
    if action not in ("scan", "load"):
        return 400, {"ok": False, "error_code": "INVALID_INPUT", "message": "action must be scan, load or unload"}
    if action == "load":
        e = st.entry(key)
        if e is None:
            return 404, {"ok": False, "error_code": "NOT_FOUND", "message": "Unknown IP grid (scan again)."}
        if e.get("position", {}).get("status") != "AT_DRILLHOLES" or e.get("status") != "READY":
            return 409, {"ok": False, "error_code": "NOT_LOADABLE",
                         "message": "This grid is not drawn: " + (e.get("reason") or e["position"].get("reason") or "")}
        if key in st.grids:
            return 200, {"ok": True, **public(s)}
        if len(st.grids) >= int(ip_grid.cfg().get("max_loaded") or 3):
            return 409, {"ok": False, "error_code": "IP_LIMIT",
                         "message": "The most IP grids that can be held at once are loaded: remove one first."}
    if not s.busy.acquire(blocking=False):
        return 409, {"ok": False, "error_code": "BUSY", "message": "The session is busy (processing or another IP step)."}
    handed = False
    try:
        connector = app.connector_for(s)  # AuthError -> the caller answers 401
        if not app.jobs.acquire(blocking=False):
            return 429, {"ok": False, "error_code": "SERVER_BUSY",
                         "message": "The server is processing other datasets. Retry in a minute."}
        need = 20.0 if action == "scan" else 30.0 + 0.4 * float(st.metas[key].get("size_mb") or 0)
        decision = memwatch.admit(need, f"ip_{action}")
        if not decision["ok"]:
            app.jobs.release()
            log.warning("ip refused code=MEMORY_BUDGET action=%s need_mb=%s used_mb=%s", action,
                        decision["need_mb"], decision["used_mb"])
            return 503, {"ok": False, "error_code": "MEMORY_BUDGET", "memory": decision,
                         "message": memwatch.describe(decision)}
        s.cancel_requested = False
        st.state, st.working, st.error = ("scanning" if action == "scan" else "loading"), (key or None), None
        st.version += 1
        gen = s.generation
        threading.Thread(target=_run, args=(app, s, st, connector, action, key, gen), name="ngm3d-ip",
                         daemon=True).start()
        handed = True
        return 202, {"ok": True, "accepted": True, **public(s)}
    finally:
        if not handed:
            s.busy.release()


def _run(app, s, st: IpState, connector, action: str, key: str, gen: int) -> None:
    t0 = time.time()
    try:
        if action == "scan":
            _scan(s, st, connector, gen)
        else:
            _load(s, st, connector, key, gen)
        st.state = "ready"
    except InterruptedError:
        st.state, st.error = "ready", {"code": "CANCELLED", "message": "Stopped; nothing was kept from this step."}
    except SourceAccessError as exc:
        st.state, st.error = "error", {"code": exc.code, "message": scrub_secrets(exc.message)}
    except MemoryError:
        st.grids.pop(key, None)
        st.state, st.error = "error", {"code": "MEMORY_BUDGET", "message": "Not enough server memory for this grid."}
    except Exception as exc:  # reported with its type only (no data in logs)
        st.state, st.error = "error", {"code": "IP_FAILED", "message": f"IP step failed ({type(exc).__name__})."}
        log.error("ip failed action=%s exception=%s", action, type(exc).__name__)
    finally:
        st.working = None
        st.version += 1
        app.jobs.release()
        s.busy.release()
        release_memory()
        log.info("ip %s done state=%s seconds=%.1f", action, st.state, time.time() - t0)


def _stopped(s, gen: int):
    return lambda: bool(s.cancel_requested) or s.generation != gen


def _scan(s, st: IpState, connector, gen: int) -> None:
    seed = _seed(s)
    root = seed.get("root")
    folders = list(seed.get("folders") or [])
    grids = list(seed.get("files") or [])
    report: dict[str, Any] = {"folders": [p for _, p in folders][:50], "plan_mode": seed.get("mode")}
    if folders:
        if root is None:
            raise SourceAccessError("NO_SESSION_CONTEXT", "The project folder of this model is no longer held in server "
                                                          "memory: generate the model again to search the IP grids.")
        sc = ip_grid.scan(connector, root, folders, stop=_stopped(s, gen))
        if s.generation != gen:
            raise InterruptedError
        report.update(sc.report())
        grids += sc.grids
    seen: set[str] = set()
    holes = _holes(s)
    entries, files, metas = [], {}, {}
    for i, f in enumerate([g for g in grids if not (g.file_id in seen or seen.add(g.file_id))]):
        if _stopped(s, gen)():
            raise InterruptedError
        key = f"g{i + 1}"
        try:
            meta = ip_grid.inspect(connector, f)
        except SourceAccessError as exc:
            meta = {"name": f.name, "status": "NOT_READ", "reason": exc.code, "size_mb": round((f.size or 0) / 1e6, 1)}
        pos = ip_grid.position(meta.get("extent_approx"), holes) if meta.get("status") == "READY" else \
            {"status": "NOT_CHECKED", "distance_km": None, "reason": ""}
        files[key], metas[key] = f, meta
        entries.append({"key": key, "name": f.name, "folder": f.path, "size_mb": meta.get("size_mb"),
                        "status": meta.get("status"), "reason": meta.get("reason") or pos.get("reason") or "",
                        "columns": meta.get("columns"), "spacing": meta.get("spacing"),
                        "extent": meta.get("extent_approx"), "position": pos,
                        "state": "available" if meta.get("status") == "READY" and pos["status"] == "AT_DRILLHOLES"
                        else "not_drawn", "report": None})
    st.grids.clear()
    st.entries, st.files, st.metas = entries, files, metas
    report["grids"] = len(entries)
    st.scan, st.scanned_at = report, time.time()


def _load(s, st: IpState, connector, key: str, gen: int) -> None:
    f, meta = st.files[key], st.metas[key]
    g = ip_grid.load(connector, f, meta, cancelled=_stopped(s, gen))
    e = st.entry(key)
    pos = ip_grid.position(g.report.get("extent"), _holes(s)) if g.report.get("cells") else \
        {"status": "NOT_CHECKED", "distance_km": None, "reason": g.report.get("reason")}
    e["report"], e["position"] = g.report, pos
    if g.report.get("cells") and pos["status"] == "AT_DRILLHOLES":
        st.grids[key] = g
        e["state"] = "loaded"
        e["reason"] = g.report.get("reason") or ""
    else:
        e["state"] = "not_drawn"
        e["reason"] = g.report.get("reason") or pos.get("reason") or ""
    log.info("ip grid loaded rows=%s cells=%s mb=%s seconds=%s", g.report.get("rows"), g.report.get("cells"),
             g.report.get("mb_read"), g.report.get("seconds"))


def grid_gz(s, query: dict[str, str]) -> tuple[int, bytes | dict[str, Any]]:
    """GET /api/ip_grid?key=&prop=eta|rho&vmin=&below=1 -> gzip JSON of the cells to draw."""
    if s.model is None or not s.model.ok:
        return 404, {"error": "No dataset is loaded in this session.", "error_code": "NO_MODEL"}
    st = state_of(s)
    g = st.grids.get(str(query.get("key") or ""))
    if g is None:
        return 404, {"error": "This IP grid is not loaded.", "error_code": "IP_NOT_LOADED"}
    prop = query.get("prop") if query.get("prop") in ip_grid.PROPS else "eta"
    vmin = None
    try:
        if query.get("vmin") not in (None, ""):
            vmin = float(query["vmin"])
    except ValueError:
        return 400, {"error": "vmin must be a number", "error_code": "INVALID_INPUT"}
    if vmin is not None and vmin != vmin:
        vmin = None
    block = ip_grid.grid_block(g, str(query["key"]), prop, vmin, below=query.get("below") == "1")
    return 200, gzip.compress(json.dumps(block, separators=(",", ":")).encode(), 5)


__all__ = ["IpState", "public", "start", "grid_gz", "state_of"]
