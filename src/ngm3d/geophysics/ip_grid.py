"""v5.4 IP (induced polarisation) 3D inversion grids from the project's geophysics folders.

A 3D inversion grid is a table of cells (easting, northing, elevation / depth, chargeability eta and/or
resistivity rho, optional lateral and depth-of-investigation masks). The files are large (tens of MB), so:

* `scan` lists the geophysics folders found by the discovery plan (bounded: folder count, depth; folders named
  like model / 3D / inversion first; raw, figure, GIS, section folders not entered) and keeps the CSV files whose
  name says 3D grid;
* `inspect` reads only the first and last bytes of a file (ranged reads): the header, the columns, the grid
  spacing and an approximate extent (first / last rows - marked as approximate);
* `load` streams one file in ranged chunks and keeps the cells inside the lateral and DOI masks as compact
  arrays (grid indices + values): nothing is written anywhere, nothing is interpolated, no cell is invented.
  Cells outside the masks, cells without a value and cells off the regular grid are counted, never dropped
  silently;
* `grid_block` is what the page draws (base64 typed arrays).

Never assumed: the coordinate system. A grid is drawn only when its extent lies at the drillholes (`position`),
which shows that both use the same projected coordinates; otherwise it is listed with the distance.
"""
from __future__ import annotations

import base64
import io
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from .. import config
from ..connectors.base import SourceAccessError
from ..models import SourceFile, SourceRoot
from ..terrain.classify import _has_keyword, _tokens

ALIASES = {
    "e": ["e_utm", "easting", "east", "x", "e", "x_utm", "utm_e", "e_m"],
    "n": ["n_utm", "northing", "north", "y", "n", "y_utm", "utm_n", "n_m"],
    "z": ["elev_m", "elevation", "elev", "z", "rl", "z_m", "elevation_m"],
    "depth": ["depth_m", "depth", "depth_below_surface_m"],
    "eta": ["eta_mvv", "eta", "chargeability", "chargeability_mvv", "m_mvv", "ip_mvv", "eta_mv_v"],
    "rho": ["rho_ohmm", "rho", "resistivity", "resistivity_ohmm", "res_ohmm"],
    "lrho": ["log10_rho", "log_rho", "log10_resistivity"],
    "lateral": ["in_lateral_mask", "lateral_mask", "inside_lateral"],
    "doi": ["inside_doi_ip", "inside_doi", "in_doi_ip", "doi_mask_ip"],
}
_SPACING = re.compile(r"(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*x\s*(\d+(?:\.\d+)?)\s*m", re.I)


def cfg() -> dict[str, Any]:
    c = dict(config.system().get("ip") or {})
    c.setdefault("folder_keywords", ["geophysics", "geophysical", "геофизик", "ip", "resistivity", "chargeability"])
    c.setdefault("priority_folder_keywords", ["3d", "model", "models", "inversion", "results", "deliverables"])
    c.setdefault("skip_folder_keywords", ["raw", "planning", "figures", "figure", "report", "reports", "gis", "vtk",
                                         "scripts", "sections", "photo", "photos", "2d", "2p5d"])
    c.setdefault("grid_file_pattern", r"(^|[^a-z])3d([^a-z]|$).*grid|grid.*(^|[^a-z])3d([^a-z]|$)")
    c.setdefault("max_folders", 200)
    c.setdefault("max_depth", 14)
    c.setdefault("chunk_mb", 4)
    c.setdefault("near_km", 3.0)
    c.setdefault("auto_load_max", 2)
    c.setdefault("max_cells", 2_000_000)
    c.setdefault("max_points", 60000)
    return c


def norm(h: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", str(h).strip().lower()).strip("_")


def is_ip_folder(name: str) -> bool:
    return _has_keyword(_tokens(name), cfg()["folder_keywords"])


def is_grid_file(sf: SourceFile) -> bool:
    n = sf.name.lower()
    return n.endswith(".csv") and re.search(cfg()["grid_file_pattern"], n) is not None


# ----------------------------------------------------------------------------- scan
@dataclass
class Scan:
    grids: list[SourceFile] = field(default_factory=list)
    folders_listed: int = 0
    skipped: list[str] = field(default_factory=list)
    unscanned: list[str] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    stopped: bool = False

    def report(self) -> dict[str, Any]:
        return {"grids": len(self.grids), "folders_listed": self.folders_listed, "skipped": self.skipped[:100],
                "unscanned": self.unscanned[:100], "issues": self.issues[:50], "stopped": self.stopped}


def scan(connector, root: SourceRoot, folders: list[tuple[str, str]], stop: Callable[[], bool] | None = None) -> Scan:
    """Breadth-first listing of the geophysics folders (folder IDs stay in memory); bounded and stoppable."""
    c = cfg()
    out = Scan()
    prio, skip = c["priority_folder_keywords"], c["skip_folder_keywords"]
    queue: list[tuple[int, str, str]] = [(0, fid, path) for fid, path in folders]
    seen: set[str] = set()
    while queue:
        # folders named like model / 3D / inversion first; then by depth
        queue.sort(key=lambda q: (not _has_keyword(_tokens(q[2].rsplit("/", 1)[-1]), prio), q[0]))
        depth, fid, path = queue.pop(0)
        if fid in seen:
            continue
        seen.add(fid)
        if out.folders_listed >= int(c["max_folders"]) or (stop is not None and stop()):
            out.stopped = True
            out.unscanned += [path] + [q[2] for q in queue]
            break
        try:
            listing = connector.list_folder(root, fid, path)
        except SourceAccessError as exc:
            out.issues.append({"path": path, "code": exc.code})
            continue
        out.folders_listed += 1
        out.grids += [f for f in listing["files"] if is_grid_file(f)]
        for cid, name in listing["folders"]:
            cpath = f"{path}/{name}".strip("/")
            if _has_keyword(_tokens(name), skip):
                out.skipped.append(cpath)
            elif depth + 1 <= int(c["max_depth"]):
                queue.append((depth + 1, cid, cpath))
            else:
                out.unscanned.append(cpath)
    out.grids.sort(key=lambda f: (f.path, f.name))
    return out


# ----------------------------------------------------------------------------- inspect
def _columns(header: list[str]) -> dict[str, int]:
    idx = {norm(h): i for i, h in enumerate(header)}
    out: dict[str, int] = {}
    for key, names in ALIASES.items():
        for n in names:
            if n in idx:
                out[key] = idx[n]
                break
    return out


def _rows(text: str, ncols: int) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        parts = line.strip().split(",")
        if len(parts) == ncols:
            rows.append(parts)
    return rows


def _num(v: str) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def inspect(connector, sf: SourceFile, head_kb: int = 64) -> dict[str, Any]:
    """Header, mapped columns, spacing and an approximate extent from the first / last bytes of the file."""
    size = int(sf.size or 0)
    n = head_kb * 1024
    head = connector.fetch_range(sf, 0, min(size, n) - 1 if size else n - 1).decode("utf-8", "replace")
    lines = head.splitlines()
    meta: dict[str, Any] = {"file": sf.full_path, "file_id": sf.file_id, "name": sf.name, "size_mb": round(size / 1e6, 1),
                            "status": "READY", "reason": ""}
    if not lines:
        return {**meta, "status": "NOT_A_GRID", "reason": "empty file"}
    header = [h.strip().lstrip("\ufeff") for h in lines[0].split(",")]
    cols = _columns(header)
    meta["columns"] = {k: header[i] for k, i in cols.items()}
    missing = [k for k in ("e", "n") if k not in cols] + ([] if ("z" in cols or "depth" in cols) else ["elevation"])
    if missing or not ({"eta", "rho", "lrho"} & set(cols)):
        return {**meta, "status": "NOT_A_GRID",
                "reason": "columns not recognised: " + ", ".join(missing + ([] if {"eta", "rho", "lrho"} & set(cols)
                                                                            else ["eta / rho"]))}
    if "z" not in cols:
        meta["status"], meta["reason"] = "NO_ELEVATION", "the grid gives depth only (no elevation column): not placed"
    first = _rows("\n".join(lines[1:-1]), len(header))
    tail_rows: list[list[str]] = []
    if size > n:
        tail = connector.fetch_range(sf, max(0, size - n), size - 1).decode("utf-8", "replace")
        tail_rows = _rows("\n".join(tail.splitlines()[1:]), len(header))
    pts = [(_num(r[cols["e"]]), _num(r[cols["n"]])) for r in first[:2000] + tail_rows[-2000:]]
    pts = [(e, nn) for e, nn in pts if e is not None and nn is not None]
    if pts:
        es, ns = [p[0] for p in pts], [p[1] for p in pts]
        meta["extent_approx"] = {"e": [min(es), max(es)], "n": [min(ns), max(ns)], "approximate": True}
    m = _SPACING.search(sf.name)
    meta["spacing"] = [float(m.group(1)), float(m.group(2)), float(m.group(3))] if m else None
    meta["rows_approx"] = int(size / max(1, len(head) / max(1, len(lines)))) if size else None
    return meta


# ----------------------------------------------------------------------------- load
@dataclass
class Grid:
    """Cells kept from one grid file. Plan position = grid indices (the lateral mesh is regular); elevation is
    kept per cell (a mesh that follows the surface is not regular in elevation, and is never resampled)."""
    meta: dict[str, Any]
    origin: tuple[float, float]
    spacing: tuple[float, float, float | None]
    ij: np.ndarray  # (n, 2) uint16
    z: np.ndarray  # float32 elevation (m)
    eta: np.ndarray | None  # float32 (NaN = no value)
    lrho: np.ndarray | None  # float32 log10(ohm m)
    depth: np.ndarray | None  # float32 depth below surface (m), when the file gives it
    report: dict[str, Any]

    @property
    def nbytes(self) -> int:
        return sum(int(a.nbytes) for a in (self.ij, self.z, self.eta, self.lrho, self.depth) if a is not None)


def _bool(s: pd.Series) -> np.ndarray:
    if s.dtype == bool:
        return s.to_numpy()
    return s.astype(str).str.strip().str.lower().isin(["true", "1", "yes", "t", "y"]).to_numpy()


def _spacing_of(v: np.ndarray) -> float | None:
    u = np.unique(np.round(v.astype(np.float64), 3))
    d = np.diff(u)
    d = d[d > 1e-6]
    return float(np.min(d)) if len(d) else None


def load(connector, sf: SourceFile, meta: dict[str, Any], cancelled: Callable[[], bool] | None = None) -> Grid:
    """Stream the file in ranged chunks; keep the cells inside the masks. Raises InterruptedError when cancelled."""
    c = cfg()
    t0 = time.time()
    size = int(sf.size or 0)
    chunk = int(float(c["chunk_mb"]) * 1024 * 1024)
    header: list[str] | None = None
    cols: dict[str, int] = {}
    use: list[int] = []
    carry = b""
    pos = 0
    parts: dict[str, list[np.ndarray]] = {k: [] for k in ("e", "n", "z", "eta", "lrho", "depth")}
    counts = {"rows": 0, "outside_lateral": 0, "below_doi": 0, "no_value": 0, "no_position": 0}
    mb = 0.0
    while pos < size:
        if cancelled is not None and cancelled():
            raise InterruptedError("IP grid load cancelled")
        data = connector.fetch_range(sf, pos, min(size, pos + chunk) - 1)
        if not data:
            break
        pos += len(data)
        mb += len(data) / 1e6
        buf = carry + data
        if pos < size:  # keep the incomplete last line for the next chunk
            cut = buf.rfind(b"\n")
            if cut < 0:
                carry = buf
                continue
            text, carry = buf[:cut + 1], buf[cut + 1:]
        else:
            text, carry = buf, b""
        s = text.decode("utf-8", "replace")
        if header is None:
            first, _, s = s.partition("\n")
            header = [h.strip().lstrip("\ufeff") for h in first.split(",")]
            cols = _columns(header)
            use = sorted(set(cols.values()))
        if not s.strip():
            continue
        df = pd.read_csv(io.StringIO(s), header=None, names=header, usecols=use, low_memory=False)
        counts["rows"] += len(df)
        keep = np.ones(len(df), dtype=bool)
        if "lateral" in cols:
            lat = _bool(df[header[cols["lateral"]]])
            counts["outside_lateral"] += int((keep & ~lat).sum())
            keep &= lat
        if "doi" in cols:
            doi = _bool(df[header[cols["doi"]]])
            counts["below_doi"] += int((keep & ~doi).sum())
            keep &= doi
        e = pd.to_numeric(df[header[cols["e"]]], errors="coerce").to_numpy(np.float64)
        n = pd.to_numeric(df[header[cols["n"]]], errors="coerce").to_numpy(np.float64)
        z = pd.to_numeric(df[header[cols["z"]]], errors="coerce").to_numpy(np.float64) if "z" in cols else \
            np.full(len(df), np.nan)
        pos_ok = np.isfinite(e) & np.isfinite(n) & np.isfinite(z)
        counts["no_position"] += int((keep & ~pos_ok).sum())
        keep &= pos_ok
        eta = pd.to_numeric(df[header[cols["eta"]]], errors="coerce").to_numpy(np.float32) if "eta" in cols else None
        if "lrho" in cols:
            lrho = pd.to_numeric(df[header[cols["lrho"]]], errors="coerce").to_numpy(np.float32)
        elif "rho" in cols:
            r = pd.to_numeric(df[header[cols["rho"]]], errors="coerce").to_numpy(np.float64)
            with np.errstate(divide="ignore", invalid="ignore"):
                lrho = np.where(r > 0, np.log10(r), np.nan).astype(np.float32)
        else:
            lrho = None
        has = np.zeros(len(df), dtype=bool)
        for v in (eta, lrho):
            if v is not None:
                has |= np.isfinite(v)
        counts["no_value"] += int((keep & ~has).sum())
        keep &= has
        parts["e"].append(e[keep])
        parts["n"].append(n[keep])
        parts["z"].append(z[keep])
        if eta is not None:
            parts["eta"].append(eta[keep])
        if lrho is not None:
            parts["lrho"].append(lrho[keep])
        if "depth" in cols:
            parts["depth"].append(pd.to_numeric(df[header[cols["depth"]]], errors="coerce").to_numpy(np.float32)[keep])
        del df
    cat = {k: (np.concatenate(v) if v else None) for k, v in parts.items()}
    e, n, z = cat["e"], cat["n"], cat["z"]
    report: dict[str, Any] = {**counts, "mb_read": round(mb, 1), "seconds": round(time.time() - t0, 1),
                              "masks": [k for k in ("lateral", "doi") if k in cols],
                              "columns": {k: header[i] for k, i in cols.items()} if header else {}}
    if e is None or not len(e):
        report.update(cells=0, status="NO_CELLS", reason="no cell inside the masks with a position and a value")
        return Grid(meta, (0.0, 0.0), (0.0, 0.0, None), np.zeros((0, 2), np.uint16), np.zeros(0, np.float32),
                    None, None, None, report)
    sp = meta.get("spacing") or [None, None, None]
    dx = sp[0] or _spacing_of(e) or 1.0
    dy = sp[1] or _spacing_of(n) or 1.0
    o = (float(np.min(e)), float(np.min(n)))
    fi = np.stack([(e - o[0]) / dx, (n - o[1]) / dy], axis=1)
    ii = np.rint(fi)
    off = (np.abs(fi - ii).max(axis=1) > 0.05) | (ii.max(axis=1) >= 65535)
    report["off_grid"] = int(off.sum())
    good = ~off
    ij = ii[good].astype(np.uint16)
    del fi, ii
    take = (lambda a: a[good] if a is not None else None)
    z_k = z[good].astype(np.float32)
    eta_k, lrho_k, depth_k = take(cat["eta"]), take(cat["lrho"]), take(cat["depth"])
    report.update(cells=int(len(ij)), status="LOADED", reason="",
                  extent={"e": [o[0], float(np.max(e))], "n": [o[1], float(np.max(n))],
                          "z": [float(np.min(z)), float(np.max(z))]},
                  spacing=[dx, dy, sp[2]], spacing_source="file name" if meta.get("spacing") else "cell coordinates")
    for key, arr in (("eta", eta_k), ("lrho", lrho_k)):
        if arr is not None and np.isfinite(arr).any():
            a = arr[np.isfinite(arr)]
            report[f"{key}_stats"] = {q: round(float(np.percentile(a, pc)), 4) for q, pc in
                                      (("min", 0), ("p50", 50), ("p90", 90), ("p99", 99), ("max", 100))}
    if report["off_grid"]:
        report["reason"] = f"{report['off_grid']} cell(s) are not on the regular plan grid and are not drawn"
    g = Grid(meta, o, (dx, dy, sp[2]), ij, z_k, eta_k, lrho_k, depth_k, report)
    report["memory_mb"] = round(g.nbytes / 1e6, 1)
    return g


# ----------------------------------------------------------------------------- position and payload
def distance_km(extent: dict[str, Any] | None, holes: list[dict[str, Any]]) -> float | None:
    """Distance (km) between a grid's plan extent and the drillhole collars' extent (0 = they overlap)."""
    if not extent or not holes:
        return None
    es = [h["e"] for h in holes if h.get("e") is not None]
    ns = [h["n"] for h in holes if h.get("n") is not None]
    if not es:
        return None
    dx = max(0.0, extent["e"][0] - max(es), min(es) - extent["e"][1])
    dy = max(0.0, extent["n"][0] - max(ns), min(ns) - extent["n"][1])
    return round(math.hypot(dx, dy) / 1000.0, 2)


def position(extent: dict[str, Any] | None, holes: list[dict[str, Any]]) -> dict[str, Any]:
    d = distance_km(extent, holes)
    if d is None:
        return {"status": "POSITION_UNKNOWN", "distance_km": None,
                "reason": "no drillhole collar position to compare the grid with"}
    near = float(cfg()["near_km"])
    if d <= near:
        return {"status": "AT_DRILLHOLES", "distance_km": d, "reason": ""}
    return {"status": "AWAY_FROM_DRILLHOLES", "distance_km": d,
            "reason": f"the grid lies {d} km from the drillholes (more than {near} km): another area or another "
                      "coordinate system - not drawn"}


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


PROPS = {"eta": "eta", "rho": "lrho"}


def grid_block(g: Grid, key: str, prop: str = "eta", vmin: float | None = None,
               max_points: int | None = None, below: bool = False) -> dict[str, Any]:
    """The page's copy of one loaded grid for ONE property: the cells at or above `vmin` (default: the 90th
    percentile), at most `max_points` of them (the highest values; the number left out is reported). `below`:
    the cells at or below `vmin` instead (default the 10th percentile; e.g. conductive = low resistivity).
    `prop` "rho" sends log10(rho). Little-endian typed arrays in base64."""
    vals = getattr(g, PROPS.get(prop, "eta"))
    out: dict[str, Any] = {"key": key, "name": g.meta.get("name"), "prop": prop, "origin": list(g.origin),
                           "spacing": list(g.spacing), "report": g.report, "n": 0, "left_out": 0}
    if vals is None:
        out["missing"] = True
        return out
    ok = np.isfinite(vals)
    if vmin is None:
        vmin = float(np.percentile(vals[ok], 10 if below else 90)) if ok.any() else 0.0
    sel = np.flatnonzero(ok & ((vals <= vmin) if below else (vals >= vmin)))
    cap = int(max_points or cfg().get("max_points") or 60000)
    out["vmin"], out["below"] = float(vmin), bool(below)
    if len(sel) > cap:
        out["left_out"] = int(len(sel) - cap)
        order = np.argsort(vals[sel], kind="stable")
        sel = sel[(order if below else order[::-1])[:cap]]
        sel.sort()
    out["n"] = int(len(sel))
    out["ij"] = _b64(g.ij[sel].astype("<u2"))
    out["z"] = _b64(g.z[sel].astype("<f4"))
    out["v"] = _b64(vals[sel].astype("<f4"))
    out["depth"] = _b64(g.depth[sel].astype("<f4")) if g.depth is not None else None
    return out


__all__ = ["Scan", "Grid", "scan", "inspect", "load", "position", "distance_km", "grid_block", "is_grid_file",
           "is_ip_folder", "cfg"]
