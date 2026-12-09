"""Terrain from the project's own rasters, aligned with the drillhole collars.

    rasters in the listing -> open each (header + one small sample, ranged reads) -> content
    class (RGB orthophoto / elevation / hillshade / spectral index / thematic) -> CRS and
    collar coverage -> one terrain patch per group of nearby collars: DEM tiles mosaicked and
    reprojected in memory onto a grid in the collar CRS, orthophoto draped as vertex colours,
    shaded relief computed from the DEM -> DEM elevation sampled at every covered collar.

Rules: nothing is invented. No CRS is assumed (a raster without a CRS, or collars without a
confirmed CRS, are not overlaid). An orthophoto without a DEM is a FLAT preview, labelled as
such. A DEM-derived collar elevation is offered only where the DEM agrees with the measured
collars it covers (or both vertical datums are stated and equal); measured elevations are
never replaced. Reads are windowed and decimated (overviews when present) under a byte budget
and a deadline; nothing is written to disk.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import math
import re
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from ..models import SourceFile
from ..util import release_memory
from .classify import (is_pointcloud, is_raster, is_vector, name_role, siblings, tcfg, unsupported_format)
from .repository import name_claims
from .drive_io import DriveRasterIO, ReadBudget, ReadLimit, gdal_env

log = logging.getLogger(__name__)

CONFIRMED_CRS = ("STATED_IN_SOURCE", "CONFIRMED_BY_USER")
ALIGNED = ("SAME_CRS", "REPROJECTED")
# v5.0 NO_SURVEYED_COLLARS: the collar table has no measured elevation at all - every hole then takes its
# elevation from the same DEM (one vertical reference, nothing mixed); labelled as an estimate, never survey-grade
USABLE_VERTICAL = ("CONSISTENT_WITH_MEASURED_COLLARS", "STATED_COMPATIBLE", "NO_SURVEYED_COLLARS")


@dataclass
class TerrainResult:
    status: str = "NO_TERRAIN"  # READY | PARTIAL | FLAT_ONLY | NO_TERRAIN | NOT_ALIGNED | FAILED | DISABLED
    message: str = ""
    collar_crs: dict[str, Any] = field(default_factory=dict)
    rasters: list[dict[str, Any]] = field(default_factory=list)
    other_files: list[dict[str, Any]] = field(default_factory=list)
    patches: list[dict[str, Any]] = field(default_factory=list)
    samples: dict[str, dict[str, Any]] = field(default_factory=dict)  # hole -> DEM sample
    vertical: list[dict[str, Any]] = field(default_factory=list)
    filled: dict[str, dict[str, Any]] = field(default_factory=dict)  # hole -> DEM-derived elevation
    hints: list[str] = field(default_factory=list)
    bytes_read: int = 0
    requests: int = 0
    seconds: float = 0.0
    # v4.4 area-based loading: every collar group (terrain patch candidate) and whether its terrain
    # was loaded in this session; per-phase time and bytes (inspection, DEM, orthophoto)
    groups: list[dict[str, Any]] = field(default_factory=list)
    phases: dict[str, dict[str, float]] = field(default_factory=dict)
    incomplete: list[str] = field(default_factory=list)  # phases stopped by their time budget
    memory: dict[str, Any] = field(default_factory=dict)  # v4.5 terrain memory plan (memory_plan)
    # v4.6: central DEM repositories, project-match choices, collar CRS suggestions (never applied)
    repository: dict[str, Any] = field(default_factory=dict)
    dem_choices: list[dict[str, Any]] = field(default_factory=list)
    crs_suggestions: list[dict[str, Any]] = field(default_factory=list)
    dem_diagnosis: dict[str, Any] = field(default_factory=dict)  # v4.7: why a DEM is (not) used, step by step
    # v5.0: the DEM / orthophoto chosen automatically and the evidence behind each choice (shown in the audit)
    selection: list[dict[str, Any]] = field(default_factory=list)
    # v5.1: every DEM candidate with its full diagnostics, every collar's elevation decision, the purpose read
    # budgets, and separate DEM / orthophoto / collar-elevation statuses
    dem_candidates: list[dict[str, Any]] = field(default_factory=list)
    collar_elevations: list[dict[str, Any]] = field(default_factory=list)
    budgets: dict[str, dict[str, Any]] = field(default_factory=dict)
    statuses: dict[str, dict[str, Any]] = field(default_factory=dict)
    # v5.2: orthophoto / DEM alignment checks of every draped orthophoto, and this server's ECW decoding state
    alignment: list[dict[str, Any]] = field(default_factory=list)
    ecw: dict[str, Any] = field(default_factory=dict)

    def report(self) -> dict[str, Any]:
        """Everything except the grids (for the terrain source report)."""
        return {"status": self.status, "message": self.message, "collar_crs": self.collar_crs,
                "rasters": self.rasters, "other_files": self.other_files, "vertical": self.vertical,
                "samples": self.samples, "filled": self.filled, "hints": self.hints,
                "patches": [{k: v for k, v in p.items() if k not in ("z", "rgb", "a", "hs")} for p in self.patches],
                "bytes_read_mb": round(self.bytes_read / 1048576, 1), "requests": self.requests,
                "seconds": round(self.seconds, 1), "groups": self.groups, "phases": self.phases,
                "incomplete": self.incomplete, "memory": self.memory, "repository": self.repository,
                "dem_choices": self.dem_choices, "crs_suggestions": self.crs_suggestions,
                "dem_diagnosis": self.dem_diagnosis, "selection": self.selection,
                "dem_candidates": self.dem_candidates, "collar_elevations": self.collar_elevations,
                "budgets": self.budgets, "statuses": self.statuses, "alignment": self.alignment, "ecw": self.ecw}

    def payload(self) -> dict[str, Any]:
        return {"status": self.status, "patches": self.patches}


# ----------------------------------------------------------------------------- helpers
def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a, dtype=np.uint8).tobytes()).decode("ascii")


def _crs_label(crs) -> str | None:
    if crs is None:
        return None
    epsg = crs.to_epsg()
    return f"EPSG:{epsg}" if epsg else (crs.to_string()[:80] if crs.to_string() else "custom")


def _vertical_name(crs) -> str | None:
    if crs is None:
        return None
    wkt = crs.to_wkt()
    for key in ("VERT_CS[", "VERTCRS[", "VERTICALCRS["):
        i = wkt.find(key)
        if i >= 0:
            return wkt[i + len(key):].split('"')[1] if '"' in wkt[i:i + 200] else "stated"
    return None


def _layout(ds, size: int, hint_mb: float) -> dict[str, Any]:
    """How the raster can be read in parts over HTTP ranges (tiled / striped, overviews)."""
    bh, bw = ds.block_shapes[0] if ds.count else (0, 0)
    tiled = bw < ds.width
    ovs = ds.overviews(1) if ds.count else []
    kind = ("COG_OR_TILED_WITH_OVERVIEWS" if tiled and ovs else "TILED_NO_OVERVIEWS" if tiled else
            "STRIPED_WITH_OVERVIEWS" if ovs else "STRIPED")
    out: dict[str, Any] = {"kind": kind, "block": [int(bw), int(bh)], "overviews": list(ovs),
                           "compression": (ds.compression.value if ds.compression else None),
                           "range_reads": "efficient" if tiled and ovs else "limited"}
    if kind != "COG_OR_TILED_WITH_OVERVIEWS" and size > hint_mb * 1048576:
        out["cog_required"] = True
        out["cog_hint"] = ("Large raster without internal tiles and overviews: terrain windows need most of the file "
                           "over HTTP. Export a Cloud Optimized GeoTIFF next to it (same name + _COG), e.g. "
                           "gdal_translate -of COG -co COMPRESS=DEFLATE -co PREDICTOR=3 -co BLOCKSIZE=512 "
                           "-co OVERVIEWS=AUTO -co RESAMPLING=AVERAGE input.tif output_COG.tif")
    return out


def _check_claims(claims: dict[str, Any], crs, res: float | None, vertical: str | None) -> dict[str, Any]:
    """What the raster NAME states compared with its metadata (a mismatch is reported, never fixed)."""
    out: dict[str, Any] = {}
    if "epsg" in claims:
        meta = crs.to_epsg() if crs is not None else None
        out["epsg"] = {"name": claims["epsg"], "metadata": meta,
                       "status": "MATCH" if meta == claims["epsg"] else "NO_CRS_IN_METADATA" if meta is None
                       else "MISMATCH"}
    if "res_m" in claims:
        ok = res is not None and abs(res - claims["res_m"]) <= max(0.02, 0.05 * claims["res_m"])
        out["res_m"] = {"name": claims["res_m"], "metadata": res,
                        "status": "MATCH" if ok else "UNKNOWN" if res is None else "MISMATCH"}
    if "vertical" in claims:
        out["vertical"] = {"name": claims["vertical"], "metadata": vertical,
                           "status": "NOT_IN_METADATA" if not vertical else
                           "MATCH" if claims["vertical"].split()[0].lower() in vertical.lower() else "DIFFERENT"}
    return out


def _zone_consistent(text: str | None, epsg: int) -> bool:
    """Does a partial collar CRS statement (e.g. 'UTM zone 49') agree with a WGS 84 / UTM EPSG code?"""
    import re as _re

    if not text or not (32601 <= epsg <= 32660 or 32701 <= epsg <= 32760):
        return False
    m = _re.search(r"zone\s*(\d{1,2})\s*([NS])?", text, _re.I)
    if not m:
        return False
    zone, hemi = int(m.group(1)), (m.group(2) or "").upper()
    return zone == epsg % 100 and (not hemi or hemi == ("N" if epsg < 32700 else "S"))


def _cluster(points: list[tuple[str, float, float]], dist: float) -> list[list[int]]:
    n = len(points)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i + 1, n):
            if math.hypot(points[i][1] - points[j][1], points[i][2] - points[j][2]) <= dist:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return sorted(groups.values(), key=len, reverse=True)


# v5.1: fill values that raster exports often leave UNDECLARED (no NoData tag). A LiDAR DEM is valid only over
# its survey footprints; around them it holds such a value, which is never an elevation.
FILL_VALUES = (-9999.0, -99999.0, -32768.0, -32767.0, 32767.0, 65535.0, -3.4028234663852886e38,
               3.4028234663852886e38, -1.0e10)
HUGE = 1e20  # |value| at or above this is never a measurement


def _undeclared_nodata(v: np.ndarray) -> dict[str, Any] | None:
    """An undeclared NoData value among sampled values: a well-known fill value, a huge magnitude, or one exact
    value repeated over many cells and far outside all other values (e.g. 0 around a survey footprint). It is
    reported and used only to MASK cells - never to change or invent a value."""
    if v.size == 0:
        return None
    big = np.abs(v) >= HUGE
    if big.any():
        return {"value": float(v[big][0]), "basis": "huge_magnitude", "cells": int(big.sum())}
    for s in FILL_VALUES:
        hit = np.isclose(v, s, rtol=1e-6, atol=1e-6)
        if hit.any():
            return {"value": s, "basis": "fill_value", "cells": int(hit.sum())}
    vals, counts = np.unique(v, return_counts=True)
    i = int(np.argmax(counts))
    if counts[i] >= max(10, 0.05 * v.size) and counts[i] < v.size:
        rest = v[v != vals[i]]
        lo, hi = (float(x) for x in np.percentile(rest, [1, 99]))
        gap = max(100.0, 2.0 * max(hi - lo, 1.0))
        if vals[i] < lo - gap or vals[i] > hi + gap:
            return {"value": float(vals[i]), "basis": "isolated_repeated_value", "cells": int(counts[i])}
    return None


def _nodata_mask(a: np.ndarray, nodata: dict[str, Any] | None) -> np.ndarray:
    """Cells holding a huge magnitude or the detected undeclared NoData value."""
    m = np.abs(a) >= HUGE
    v = (nodata or {}).get("value")
    if v is not None and math.isfinite(v) and abs(v) < HUGE:
        m |= np.isclose(a, v, rtol=1e-6, atol=1e-6)
    return m


def _sample_windows(ds, sample_mb: float, points: list[tuple[float, float]] | None, max_points: int):
    """v5.1: where the content is sampled - the centre, four quadrant points and up to `max_points` collar
    positions (a DEM is valid only over its survey footprints; its centre may well be NoData). Bounded in bytes:
    a striped raster is read in full-width strips, so each window has few rows."""
    from rasterio.windows import Window

    w, h = ds.width, ds.height
    striped = ds.block_shapes[0][1] >= w
    cells = []
    for x, y in (points or [])[:max(0, max_points)]:  # the collar positions first: where a DEM must have data
        try:
            r, c = ds.index(x, y)
        except Exception:  # noqa: BLE001 - a point that cannot be indexed is simply not sampled
            continue
        if 0 <= r < h and 0 <= c < w:
            cells.append((int(c), int(r), "collar"))
    cells += [(int(fx * w), int(fy * h), "grid") for fx, fy in
              ((0.5, 0.5), (0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75))]
    cw = min(w, 1024 if striped else 256)
    ch = min(h, 256)
    if striped:  # rows are full-width strips: the windows share the sample budget (at least 4 rows each)
        row_bytes = w * np.dtype(ds.dtypes[0]).itemsize * max(1, ds.count)
        rows = max(4, int(sample_mb * 1048576 // max(1, row_bytes)))
        cells = cells[:max(1, rows // 4)]
        ch = min(ch, max(4, rows // len(cells)))
    out = []
    for c, r, kind in cells:
        c0, r0 = min(max(0, c - cw // 2), w - cw), min(max(0, r - ch // 2), h - ch)
        out.append((Window(c0, r0, cw, ch), kind))
    return out


def _content(ds, sample_mb: float = 8.0, points: list[tuple[float, float]] | None = None,
             expect: str | None = None, max_points: int = 8) -> tuple[str, dict[str, Any]]:
    """Content class from bands, data type and small samples of the values (v5.1: several windows - centre,
    quadrants and the collar positions inside the raster - not one central window; undeclared NoData masked).
    `expect` = "elevation" when the name or the user says DEM/DSM: then integer elevations with little relief in
    the sampled windows are not mistaken for class codes."""
    dtype = ds.dtypes[0]
    ci = [c.name for c in ds.colorinterp]
    if ds.count >= 3 and dtype in ("uint8", "uint16"):
        if ci[:3] == ["red", "green", "blue"] or (ds.count in (3, 4) and dtype == "uint8"):
            return "rgb", {}
        return "multispectral", {}
    if ds.count >= 3:
        return "multispectral", {}
    parts, wins = [], []
    for win, kind in _sample_windows(ds, sample_mb, points, max_points):
        a = ds.read(1, window=win, out_shape=(min(int(win.height), 64), min(int(win.width), 64)), masked=True)
        x = np.asarray(a.compressed(), dtype="float64")
        x = x[np.isfinite(x)]
        parts.append(x)
        wins.append({"kind": kind, "cells": int(a.size), "values": int(x.size)})
    v = np.concatenate(parts) if parts else np.zeros(0)
    nd = _undeclared_nodata(v) if dtype not in ("uint8",) else None
    if nd is not None:
        v = v[~_nodata_mask(v, nd)]
    if nd is not None:
        for w_, x in zip(wins, parts):
            w_["values"] = int((~_nodata_mask(x, nd)).sum())
    stats: dict[str, Any] = {
        "windows": len(wins), "windows_with_data": sum(1 for w_ in wins if w_["values"]),
        "collar_windows": sum(1 for w_ in wins if w_["kind"] == "collar"),
        "collar_windows_with_data": sum(1 for w_ in wins if w_["kind"] == "collar" and w_["values"]),
        "valid_values": int(v.size), "nodata_declared": ds.nodata, "nodata_undeclared": nd}
    if v.size < 10:
        return "empty_sample", stats
    scale, offset = (ds.scales[0] or 1.0), (ds.offsets[0] or 0.0)
    v = v * scale + offset
    p2, p98 = (float(x) for x in np.percentile(v, [2, 98]))
    uniq = np.unique(np.round(v, 6)).size
    stats.update(p2=round(p2, 3), p98=round(p98, 3), unique_values=int(min(uniq, 1000)))
    integer_valued = bool(np.all(np.abs(v - np.round(v)) < 1e-9))
    in_range = -500.0 <= p2 and p98 <= 9000.0 and p98 - p2 > 0.01
    if dtype == "uint8":
        return ("thematic" if uniq <= 32 else "grayscale"), stats
    if integer_valued and uniq <= 32 and not (expect == "elevation" and in_range and p98 > 32):
        return "thematic", stats
    if dtype.startswith("float") and p2 >= -1.5 and p98 <= 1.5:
        return "spectral_index", stats
    if in_range:
        return "elevation", stats
    return "unrecognised", stats


def _rejection_note(status: str, content: str, stats: dict[str, Any]) -> str:
    """v5.1: the exact content check that failed, with the numbers behind it (no data values beyond them)."""
    s = stats or {}
    nd = s.get("nodata_undeclared")
    nd_txt = (f"; undeclared NoData {nd['value']:g} masked ({nd['basis']})" if nd else "")
    where = (f"{s.get('windows', 0)} windows (centre, 4 quadrants, {s.get('collar_windows', 0)} collar position(s))")
    if status == "NO_VALID_SAMPLE":
        return (f"NO_VALID_SAMPLE: every sampled value was NoData in {where}; declared NoData "
                f"{s.get('nodata_declared')}{nd_txt}")
    if status == "UNRECOGNISED_CONTENT":
        return (f"values p2 {s.get('p2')} / p98 {s.get('p98')} in {where} are not elevations in metres (expected "
                f"-500 to 9000 m with relief){nd_txt}")
    if status == "DERIVED_PRODUCT" and content in ("thematic", "spectral_index"):
        return (f"content looks like a {content.replace('_', ' ')} ({s.get('unique_values')} distinct values, p2 "
                f"{s.get('p2')} / p98 {s.get('p98')}) - not elevation or orthophoto")
    if status in ("GRAYSCALE_UNUSED", "MULTISPECTRAL_NOT_RGB", "RGB_RENDERING_NOT_ORTHO", "CONTENT_MISMATCH",
                  "OVERRIDE_REJECTED_CONTENT", "ELEVATION_UNCONFIRMED"):
        return f"content {content or 'unknown'} does not fit its name or the chosen role ({status})"
    return ""


def _conversion(f: SourceFile, nrole: str | None, why: str) -> dict[str, Any]:
    """v5.1: what an unsupported raster needs (it is never opened: no bytes are spent on it). The conversion runs
    in an authorised cloud environment with a GDAL that has the format's driver; adding the result to Drive needs
    the user's approval."""
    ortho = nrole == "ortho" or nrole is None
    code = "ORTHOPHOTO_CONVERSION_REQUIRED" if ortho else "DEM_CONVERSION_REQUIRED"
    # v5.2: the copy keeps the original's name stem, so the next run finds it as the COG equivalent by itself
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", f.name or "input")
    out = f"{stem}_RGB_COG.tif" if ortho else f"{stem}_COG.tif"
    cmd = (f'gdal_translate -of COG -co COMPRESS=JPEG -co QUALITY=90 -co BLOCKSIZE=512 -co OVERVIEWS=AUTO '
           f'-co BIGTIFF=YES -b 1 -b 2 -b 3 "{f.name}" "{out}"' if ortho else
           f'gdal_translate -of COG -co COMPRESS=DEFLATE -co PREDICTOR=3 -co BLOCKSIZE=512 -co OVERVIEWS=AUTO '
           f'-co RESAMPLING=AVERAGE -co BIGTIFF=YES "{f.name}" "{out}"')
    return {"code": code, "format": why, "command": cmd,
            "note": "convert in an authorised cloud environment with a GDAL build that has this driver, then put "
                    "the Cloud Optimized GeoTIFF next to the original (only with your approval) - it is used "
                    "automatically on the next run"}


def _decide_role(content: str, nrole: str | None, basis: str, override: str | None) -> tuple[str | None, str]:
    """(role, status). Only content-compatible roles are accepted - also for user overrides."""
    if override == "ignore":
        return None, "IGNORED_BY_USER"
    if content == "empty_sample":  # v5.1: explicit - never folded into "unrecognised"
        return None, "NO_VALID_SAMPLE"
    if override in ("dem", "dsm"):
        return (override, "OK") if content in ("elevation", "unrecognised") else (None, "OVERRIDE_REJECTED_CONTENT")
    if override == "ortho":
        return ("ortho", "OK") if content in ("rgb", "multispectral") else (None, "OVERRIDE_REJECTED_CONTENT")
    if nrole == "derived":
        return None, "DERIVED_PRODUCT"
    if content == "rgb":
        if nrole in (None, "ortho"):
            return "ortho", "OK"
        return None, "RGB_RENDERING_NOT_ORTHO"  # e.g. a colour-rendered DEM or hillshade image
    if content == "elevation":
        if nrole in ("dem", "dsm"):
            return nrole, "OK"
        if nrole == "hillshade":
            return "hillshade", "OK"
        if nrole == "ortho":
            return None, "CONTENT_MISMATCH"
        return None, "ELEVATION_UNCONFIRMED"  # looks like elevation, nothing names it so: not used
    if content == "grayscale":
        return ("hillshade", "OK") if nrole == "hillshade" else (None, "GRAYSCALE_UNUSED")
    if content in ("spectral_index", "thematic"):
        return None, "DERIVED_PRODUCT"
    if content == "multispectral":
        return None, "MULTISPECTRAL_NOT_RGB"
    return None, "UNRECOGNISED_CONTENT"


# ----------------------------------------------------------------------------- main
class _Builder:
    def __init__(self, connector, files: list[SourceFile], collars: pd.DataFrame, crs: dict[str, Any],
                 roles: dict[str, str], progress: Callable[[str], None] | None,
                 cancelled: Callable[[], bool] | None, area_holes: set[str] | None = None,
                 phase: Callable[[str], None] | None = None, deadline: Callable[[str], float] | None = None,
                 repository: dict[str, dict[str, Any]] | None = None, dem_choice: str | None = None):
        self.cfg = tcfg()
        self.repo = dict(repository or {})  # raster file_id -> {repository, match, group, project_key}
        self.dem_choice = dem_choice
        self.area_holes = set(area_holes) if area_holes else None
        self.phase_cb = phase or (lambda name: None)
        self.deadline_for = deadline
        self._phase: str | None = None
        self._phase_t0 = 0.0
        self._phase_b0 = 0
        self.connector, self.files, self.collars, self.crs_info = connector, files, collars, crs or {}
        self.roles = roles or {}
        self.progress = progress or (lambda detail: None)
        # v5.1: purpose budgets inside the total (config terrain.budgets): DEM inspection, collar sampling, DEM
        # terrain, orthophoto inspection, orthophoto texture - a low-priority raster never spends the DEM's share
        self.budget = ReadBudget(self.cfg.get("max_read_mb", 350) * 1048576, self.cfg.get("max_seconds", 240),
                                 cancelled, pools=dict(self.cfg.get("budgets") or {}))
        self.tier: dict[str, int] = {}  # file_id -> DEM-first priority tier (TIERS)
        self.rio = DriveRasterIO(connector, self.budget, int(self.cfg.get("cache_mb", 48)),
                                 int(self.cfg.get("chunk_kb", 1024)), int(self.cfg.get("readahead_chunks", 8)))
        self.res = TerrainResult()
        self.meta: dict[str, dict[str, Any]] = {}  # file_id -> internal info (crs object, sidecars)
        self.n_groups = 0
        self.overview_memory_stop = False  # v5.1: the overview did not fit the memory headroom at its coarsest
        self.t_end = self.budget.deadline  # the whole terrain read never runs past terrain.max_seconds

    def phase(self, name: str | None) -> None:
        """Switch the terrain phase: its own deadline (engine StageClock), time and bytes recorded."""
        now = time.monotonic()
        if self._phase:
            p = self.res.phases.setdefault(self._phase, {"seconds": 0.0, "bytes": 0})
            p["seconds"] = round(p["seconds"] + now - self._phase_t0, 3)
            p["bytes"] += self.budget.used - self._phase_b0
            if now > self.budget.deadline and self._phase not in self.res.incomplete:
                self.res.incomplete.append(self._phase)
        self._phase, self._phase_t0, self._phase_b0 = name, now, self.budget.used
        if name:
            self.budget.deadline = min(self.t_end, self.deadline_for(name)) if self.deadline_for else self.t_end
            self.phase_cb(name)

    def note_limit(self, code: str) -> None:
        if code == "TIME_LIMIT" and self._phase and self._phase not in self.res.incomplete:
            self.res.incomplete.append(self._phase)

    # .................................................................. inventory
    def inventory(self) -> list[SourceFile]:
        rasters = []
        for f in self.files:
            if is_raster(f):
                if f.name.lower().endswith(".asc") and (f.size or 0) > self.cfg.get("max_asc_mb", 50) * 1048576:
                    continue
                rasters.append(f)
            elif is_vector(f) or is_pointcloud(f):
                self.res.other_files.append({
                    "file_id": f.file_id, "name": f.name, "path": f.path,
                    "kind": "point_cloud" if is_pointcloud(f) else "vector",
                    "size_mb": round((f.size or 0) / 1048576, 1),
                    "status": "LISTED_NOT_USED",
                    "note": ("LAS/LAZ point clouds are not gridded in the browser; a DEM/DTM raster is used" if
                             is_pointcloud(f) else "boundaries/vectors are listed; not drawn in this version")})

        def priority(f: SourceFile):
            role, basis = name_role(f)
            tier = self.tier_of(f, role)
            self.tier[f.file_id] = tier
            return (tier, {"name": 0, "folder": 1, "": 2}.get(basis, 2), f.path, f.name)
        return sorted(rasters, key=priority)

    def tier_of(self, f: SourceFile, role: str | None) -> int:
        """v5.1 DEM-first priority (a name match gives priority, never validity - every raster's content is
        checked): -2 the user's DEM choice, -1 a user role, 0 a project-matched repository DEM, 1 another
        project DEM/DTM (project folder, or a repository DEM checked by footprint), 2 DSM, 3 orthophoto,
        4 other rasters, 5 other repository rasters, 6 never opened (derived by name, unsupported format)."""
        if self.dem_choice and f.file_id == self.dem_choice:
            return -2
        user = self.roles.get(f.file_id)
        if user in ("dem", "dsm", "ortho"):
            return -1
        if role == "derived" or unsupported_format(f):
            return 6
        info = self.repo.get(f.file_id)
        if role == "dem":
            return 0 if info is not None and info["match"] == "name" else 1
        if role == "dsm":
            return 2
        if info is not None and info["match"] == "name" and not role:
            return 1  # named for this project in a DEM repository, role unknown by name: checked as a DEM
        if role == "ortho":
            return 3
        return 5 if info is not None else 4

    def elevation_candidate(self, f: SourceFile) -> bool:
        user = self.roles.get(f.file_id)
        if user:
            return user in ("dem", "dsm")
        return self.tier.get(f.file_id, 4) <= 2

    # .................................................................. inspection
    def inspect(self, f: SourceFile, collar_crs, pts, purpose: str | None = None) -> dict[str, Any]:
        """Header, layout, CRS, collar positions, content sample, role and - for a terrain role - the values at
        the collars inside. v5.1: the collar positions are found BEFORE the content check, which samples there
        too (a LiDAR DEM is NoData outside its survey footprints, so one central window can miss all data);
        reads count against `purpose` (DEM or other-raster inspection) and the collar sampling against its own
        budget."""
        from rasterio.crs import CRS
        from rasterio.warp import transform as warp_xy

        nrole, basis = name_role(f)
        sides = siblings(self.files, f)
        row: dict[str, Any] = {
            "file_id": f.file_id, "name": f.name, "path": f.path, "size_mb": round((f.size or 0) / 1048576, 1),
            "name_role": nrole or "", "name_basis": basis, "sidecars": [s.name for s in sides],
            "user_role": self.roles.get(f.file_id, ""), "status": "", "content": "", "role": "",
            "crs": None, "crs_source": "", "vertical_datum": None, "alignment": "", "collars_in_bounds": 0,
            "collars_valid": 0, "used_for": [], "note": ""}
        if f.file_id in self.tier:
            row["tier"] = self.tier[f.file_id]
        if purpose:
            row["budget"] = purpose
        info = self.repo.get(f.file_id)
        row["source"] = f"repository {info['repository']}" if info else "project folder"
        if info:
            row["repository_match"] = info["match"]
            row["match_group"] = info["group"]
        claims = name_claims(f.name)
        if claims:
            row["name_claims"] = claims
        if nrole == "derived" and self.roles.get(f.file_id) not in ("dem", "dsm", "ortho"):
            # FeOx / spectral index / geophysics / classification by its name: never terrain - not opened
            row.update(status="DERIVED_PRODUCT", note="thematic or derived product by its name (not elevation "
                                                      "or orthophoto) - not opened")
            return row
        why = unsupported_format(f)
        if f.name.lower().endswith(".ecw"):
            # v5.2: ECW is decoded natively only with the SDK driver, a verified decode and a declared server
            # licence (capability.ecw_capability); otherwise it is not opened and needs its approved COG
            from .capability import ecw_capability

            cap = ecw_capability()
            row["ecw"] = {k: cap.get(k) for k in ("status", "driver_registered", "decode_verified", "licence")}
            if cap.get("status") != "ECW_NATIVE_AVAILABLE":
                conv = _conversion(f, nrole, why or "ECW (ERDAS ECW/JP2 SDK, proprietary)")
                code = cap.get("status") or "ECW_DECODER_UNAVAILABLE"
                row.update(status=code, conversion=conv,
                           note=f"{code}: {cap.get('verify_detail') or ''} - not opened (0 bytes read). "
                                f"{conv['code']}: convert it once to a Cloud Optimized GeoTIFF in an authorised "
                                f"cloud environment ({conv['command']}; docs/ecw_conversion.md) - {conv['note']}.")
                return row
            import os

            os.environ.setdefault("ECW_CACHE_MAXMEM", str(int(cap.get("cache_max_mb") or 32) * 1048576))
            why = None  # native, bounded: opened like any raster (windowed / overview decoding only)
        if why:
            # v5.1: rejected BEFORE any read (no bytes, no inspection slot): the conversion it needs
            conv = _conversion(f, nrole, why)
            row.update(status="DRIVER_UNAVAILABLE", conversion=conv,
                       note=f"{conv['code']}: {why} - this GDAL build cannot decode it; not opened (0 bytes read). "
                            f"Convert it to a Cloud Optimized GeoTIFF: {conv['command']} ({conv['note']}).")
            return row
        if not f.size:
            row.update(status="UNREADABLE", note="size unknown (not a downloadable file)")
            return row
        sample_chunk = int(min(float(self.cfg.get("sample_chunk_kb", 128)), float(self.cfg.get("chunk_kb", 1024)))) * 1024
        try:
            with self.budget.purpose(purpose), self.rio.open(f, sides) as ds:
                row.update(driver=ds.driver, width=ds.width, height=ds.height, bands=ds.count, dtype=ds.dtypes[0],
                           overviews=ds.overviews(1) if ds.count else [], nodata=ds.nodata,
                           units=(ds.units[0] or "") if ds.units else "")
                row["layout"] = _layout(ds, f.size or 0, float(self.cfg.get("cog_hint_mb", 200)))
                crs, src = ds.crs, "raster"
                if not crs:
                    prj = next((s for s in sides if s.name.lower().endswith(".prj")), None)
                    if prj is not None:
                        try:
                            crs = CRS.from_wkt(self.rio.reader(prj).read(0, prj.size or 0).decode("utf-8", "replace"))
                            src = "prj sidecar"
                        except Exception:  # an unreadable .prj is reported, never guessed
                            crs = None
                georef = not ds.transform.is_identity
                row["north_up"] = bool(georef and ds.transform.b == 0 and ds.transform.d == 0)
                row["res"] = round(abs(ds.res[0]), 4) if georef else None
                row["bounds"] = [round(float(b), 3) for b in ds.bounds] if georef else None
                row["crs"] = _crs_label(crs)
                row["crs_source"] = src if crs else ""
                row["vertical_datum"] = _vertical_name(crs)
                if claims:
                    row["name_check"] = _check_claims(claims, crs, row.get("res"), row["vertical_datum"])
                # where the collars fall in this raster (its own CRS) - before the content check
                inside: list[tuple] = []
                align = ""
                if georef and crs and collar_crs is not None:
                    try:
                        same = crs == collar_crs
                        xs, ys = ([p[1] for p in pts], [p[2] for p in pts]) if same or not pts else \
                            warp_xy(collar_crs, crs, [p[1] for p in pts], [p[2] for p in pts])
                        align = "SAME_CRS" if same else "REPROJECTED"
                        b = ds.bounds
                        inside = [(p[0], x, y, p[3]) for p, x, y in zip(pts, xs, ys)
                                  if b.left <= x <= b.right and b.bottom <= y <= b.top]
                    except Exception:
                        align = "TRANSFORM_FAILED"
                striped = ds.block_shapes[0][1] >= ds.width
                expect = "elevation" if (self.roles.get(f.file_id) or nrole) in ("dem", "dsm") else None
                chunks = self.rio.reader(f).small_chunks(sample_chunk) if striped else contextlib.nullcontext()
                with chunks:
                    content, stats = _content(ds, float(self.cfg.get("sample_mb", 8)),
                                              [(x, y) for _, x, y, _ in inside], expect,
                                              int(self.cfg.get("content_collar_windows", 8)))
                row["content"] = content
                row["sample"] = stats
                nodata = stats.get("nodata_undeclared")
                role, status = _decide_role(content, nrole, basis, self.roles.get(f.file_id))
                row["role"], row["status"] = role or "", status
                if status != "OK":
                    row["note"] = _rejection_note(status, content, stats)
                if not georef:
                    row.update(status="NOT_GEOREFERENCED", role="",
                               note="no georeferencing (identity geotransform, no world file): cannot be placed")
                    return row
                self.meta[f.file_id] = {"crs": crs, "sides": sides, "sf": f, "res": abs(ds.res[0]),
                                        "bounds": ds.bounds, "row": row, "nodata": nodata}
                if not crs:
                    row["alignment"] = "RASTER_CRS_MISSING"
                    return row
                if collar_crs is None:
                    row["alignment"] = "COLLAR_CRS_UNKNOWN"
                    self._crs_hint(row, crs, ds.bounds, pts)
                    return row
                row["alignment"] = align
                if align == "TRANSFORM_FAILED":
                    return row
                row["collars_in_bounds"] = len(inside)
                self.meta[f.file_id]["inside"] = {p[0] for p in inside}
                if not inside:
                    row["alignment"] = "NO_OVERLAP"
                    return row
                if role in ("dem", "dsm", "ortho", "hillshade"):
                    self._sample_at_collars(ds, f, row, inside, nodata, role, purpose, sample_chunk)
                    if info and info["match"] in ("spatial", "similar"):
                        what = ("its name is similar to this project's name" if info["match"] == "similar"
                                else "not named for this project")
                        row["note"] = (f"{what}; its verified footprint contains {row['collars_valid']} "
                                       "collar(s) with valid elevation in the confirmed collar CRS")
        except ReadLimit as exc:
            if exc.code == "CANCELLED":
                raise
            self.note_limit(exc.code)
            row.update(status=exc.code, note=self._limit_note(exc))
        except Exception as exc:
            err = self.rio.error_of(f)
            if isinstance(err, ReadLimit):
                if err.code == "CANCELLED":
                    raise err
                self.note_limit(err.code)
                row.update(status=err.code, note=self._limit_note(err))
            elif err is not None and err.__class__.__name__ == "SourceAccessError":
                # Google Drive refused or failed the ranged read: the actual code and reason, not "unreadable"
                # (terrain never stops the drillhole model - even an expired sign-in is reported here)
                d = dict(getattr(err, "detail", None) or {})
                why = f"HTTP {d.get('http_status')}" + (f" {d['reason']}" if d.get("reason") else "")
                row.update(status="ACCESS_ERROR", note=f"Google Drive: {err.code} ({why})", access={
                    **d, "code": err.code, "message": err.message})
            else:
                row.update(status="UNREADABLE", note=f"cannot be opened ({type(exc).__name__})")
        finally:
            if purpose:
                rem = self.budget.pool_remaining(purpose)
                row["budget_remaining_mb"] = None if rem is None else round(rem / 1048576, 1)
        return row

    def _sample_at_collars(self, ds, f: SourceFile, row: dict, inside: list[tuple], nodata, role: str,
                           purpose: str | None, chunk: int) -> None:
        """The raster value at every collar inside (v5.1: right after the content check, in small ranges, under
        the collar-sampling budget for a DEM/DSM). A budget that runs out keeps what was sampled and says so -
        the raster itself stays valid."""
        valid: dict[str, float] = {}
        sc, off = (ds.scales[0] or 1.0), (ds.offsets[0] or 0.0)
        pool = "collar_sampling" if role in ("dem", "dsm") else purpose
        done = 0
        try:
            with self.budget.purpose(pool), self.rio.reader(f).small_chunks(chunk):
                for hole, x, y, _ in inside:
                    v = next(ds.sample([(x, y)], indexes=1, masked=True))
                    err = self.rio.error_of(f)
                    if isinstance(err, ReadLimit):
                        raise err
                    done += 1
                    val = v[0]
                    if np.ma.is_masked(val) or not np.isfinite(float(val)):
                        continue
                    if _nodata_mask(np.asarray([float(val)]), nodata)[0]:
                        continue
                    valid[hole] = float(val) * sc + off
        except ReadLimit as exc:
            if exc.code == "CANCELLED":
                raise
            self.note_limit(exc.code)
            self.rio.clear_error(f)
            row["sampling"] = {"status": exc.code, "budget": pool, "collars_sampled": done,
                               "collars_inside": len(inside)}
            row["note"] = (f"collar sampling stopped by the {pool or 'terrain'} read limit ({exc.code}) after "
                           f"{done} of {len(inside)} collar(s)")
        except Exception as exc:  # noqa: BLE001 - a GDAL error inside the sample: reported via the reader
            err = self.rio.error_of(f)
            if isinstance(err, ReadLimit):
                if err.code == "CANCELLED":
                    raise err
                self.note_limit(err.code)
                self.rio.clear_error(f)
                row["sampling"] = {"status": err.code, "budget": pool, "collars_sampled": done,
                                   "collars_inside": len(inside)}
                row["note"] = (f"collar sampling stopped by the {pool or 'terrain'} read limit ({err.code}) after "
                               f"{done} of {len(inside)} collar(s)")
            else:
                raise exc
        else:
            row["sampling"] = {"status": "OK", "budget": pool, "collars_sampled": done, "collars_inside": len(inside)}
        row["collars_valid"] = len(valid)
        self.meta[f.file_id]["valid"] = valid

    _POOL_LABEL = {"dem_inspect": "DEM inspection", "collar_sampling": "collar sampling", "dem_terrain": "DEM terrain",
                   "ortho_inspect": "orthophoto / other raster inspection", "ortho_texture": "orthophoto texture"}

    def _limit_note(self, exc: ReadLimit) -> str:
        p = getattr(exc, "purpose", None)
        if p:
            cap = (self.budget.pools.get(p) or {})
            lim = (f"{cap['max_bytes'] // 1048576} MB" if exc.code == "READ_BUDGET_EXCEEDED" and cap.get("max_bytes")
                   else f"{cap.get('max_seconds'):.0f} s" if cap.get("max_seconds") else "")
            return f"stopped by the {self._POOL_LABEL.get(p, p)} budget{(' (' + lim + ')') if lim else ''}: {exc.code}"
        return "stopped by the terrain read limit"

    def _resolve_repository(self, collar_crs) -> None:
        """Project-match ambiguity among central-repository DEMs: rasters named for different projects
        that both match (and cover the collars, when that can be checked) are not used until the user
        chooses one; the user's choice excludes the other groups."""
        res = self.res
        rows = [r for r in res.rasters if r.get("repository_match") == "name"
                and (r.get("role") in ("dem", "dsm") or (not r.get("role") and r.get("name_role") in ("dem", "dsm")))]
        if collar_crs is not None:
            rows = [r for r in rows if r.get("collars_in_bounds")] or []
        groups = sorted({r["match_group"] for r in rows})
        if self.dem_choice:
            chosen = next((r for r in res.rasters if r["file_id"] == self.dem_choice), None)
            keep = chosen.get("match_group") if chosen else None
            for r in res.rasters:
                if r.get("repository_match") and r.get("match_group") != keep and r["file_id"] != self.dem_choice \
                        and r.get("role") in ("dem", "dsm"):
                    r.update(status="NOT_SELECTED_BY_USER", note="another DEM was chosen for this project")
            return
        if len(groups) <= 1:
            return
        # v5.0: decided automatically when the actual rasters decide it - the project whose DEM holds valid
        # elevations at the most collars in the confirmed CRS, then bare-earth DEM before DSM, then the finer
        # cell. Only a true tie (same evidence) is left to the user (Advanced options -> Use this DEM).
        if collar_crs is not None:
            def score(r):
                return (int(r.get("collars_valid") or 0), r.get("role") == "dem" or r.get("name_role") == "dem",
                        -float(r.get("res") or 1e9))
            best = {g: max((score(r) for r in rows if r["match_group"] == g)) for g in groups}
            ranked = sorted(groups, key=lambda g: best[g], reverse=True)
            if best[ranked[0]] > best[ranked[1]] and best[ranked[0]][0] > 0:
                keep = ranked[0]
                for r in res.rasters:
                    if r.get("repository_match") and r.get("match_group") != keep and r.get("role") in ("dem", "dsm"):
                        r.update(status="NOT_SELECTED_AUTO",
                                 note=f"another project's DEM covers more collars ({best[keep][0]} with valid "
                                      f"elevation vs {best[r['match_group']][0] if r['match_group'] in best else 0})")
                res.hints.append(f"{len(groups)} repository projects match this project's name; the DEM with valid "
                                 f"elevations at {best[keep][0]} collar(s) was selected automatically.")
                return
        for r in rows:
            res.dem_choices.append({"file_id": r["file_id"], "name": r["name"], "group": r["match_group"],
                                    "res": r.get("res"), "crs": r.get("crs"), "size_mb": r.get("size_mb"),
                                    "collars_in_bounds": r.get("collars_in_bounds", 0)})
            r.update(status="AMBIGUOUS_PROJECT_MATCH",
                     note=f"{len(groups)} different projects in the DEM repository match this project's name - "
                          "choose the DEM to use (Use this DEM)")
        res.hints.append(f"The central DEM repository has DEMs named for {len(groups)} different projects that match "
                         "this project. None is used until one is chosen (Terrain report → Use this DEM).")

    def _crs_hint(self, row, crs, bounds, pts) -> None:
        """Collars without a confirmed CRS: say whether their numbers fall inside this raster
        when read in the raster's CRS - a hint for the user to confirm, never applied."""
        if not pts or not row.get("role"):
            return
        inside = sum(1 for p in pts if bounds.left <= p[1] <= bounds.right and bounds.bottom <= p[2] <= bounds.top)
        epsg = crs.to_epsg() if crs is not None else None
        if inside and epsg and row.get("role") in ("dem", "dsm", "ortho"):
            sug = next((x for x in self.res.crs_suggestions if x["epsg"] == epsg), None)
            if sug is None:
                sug = {"epsg": int(epsg), "rasters": [], "collars_inside": 0, "collars_total": len(pts),
                       "source_text": self.crs_info.get("text"), "consistent_with_source_text":
                       _zone_consistent(self.crs_info.get("text"), int(epsg)),
                       "basis": "collar coordinates fall inside the raster footprint when read in its CRS "
                                "(a numeric check, not evidence of the collar survey's CRS)"}
                self.res.crs_suggestions.append(sug)
            sug["rasters"].append(row["name"])
            sug["collars_inside"] = max(sug["collars_inside"], inside)
        if inside:
            hint = (f"{inside} collar(s) fall inside {row['name']} if the collars are in {row['crs']}. "
                    f"Confirm the collar CRS (Terrain → Confirm the collar CRS) to use this terrain.")
            row["note"] = hint
            if hint not in self.res.hints:
                self.res.hints.append(hint)

    # .................................................................. reading
    def read_layer(self, fid: str, aoi, transform, shape, collar_crs, kind: str):
        """Window of one raster, decimated and reprojected onto the patch grid (NaN = no data)."""
        import rasterio.windows as rw
        from affine import Affine
        from rasterio.enums import Resampling
        from rasterio.warp import reproject, transform_bounds

        m = self.meta[fid]
        f = m["sf"]
        with self.rio.open(f, m["sides"]) as ds:
            rb = transform_bounds(collar_crs, ds.crs, *aoi, densify_pts=21)
            full = rw.Window(0, 0, ds.width, ds.height)
            w = rw.from_bounds(*rb, transform=ds.transform)
            c0, r0 = math.floor(w.col_off), math.floor(w.row_off)
            c1, r1 = math.ceil(w.col_off + w.width), math.ceil(w.row_off + w.height)
            try:
                win = rw.intersection(rw.Window(c0, r0, c1 - c0, r1 - r0), full)
            except rw.WindowError:
                return None, 0.0
            if win.width < 1 or win.height < 1:
                return None, 0.0
            cell_r = (rb[2] - rb[0]) / shape[1]
            factor = max(1.0, cell_r / abs(ds.res[0]))
            out_h, out_w = max(1, math.ceil(win.height / factor)), max(1, math.ceil(win.width / factor))
            ovs = ds.overviews(1) or []
            level = max([o for o in ovs if o <= factor], default=1)
            striped = ds.block_shapes[0][1] >= ds.width  # untiled: every row read is a full-width strip
            cols = ds.width if striped else win.width
            est = (f.size or 0) * (cols * win.height) / max(1, ds.width * ds.height) / (level ** 2)
            # v5.0: GDAL's read-ahead pulls more than the bare estimate (the 1.3 GB benchmark DEM: 245 MB
            # estimated, 314 MB fetched) - a margin keeps a full read from running out of budget midway
            need = est * float(self.cfg.get("read_estimate_margin", 1.35))
            # v5.0: a striped raster's full-width window is row-sampled already above a few tens of MB, not
            # only when it would exhaust the budget (a per-area window could fit the budget on paper and
            # still transfer hundreds of MB); tiled rasters read only their blocks and keep the full read
            cap = float(self.cfg.get("striped_full_read_max_mb", 64)) * 1048576 if striped else math.inf
            rows = None
            if need > min(self.budget.remaining, cap):
                # v4.8: a striped raster without overviews (a plain DEM export) need not be read whole for
                # a coarse grid - only the strips holding the grid's rows, in small ranges. Admitted only
                # when that estimate fits the read budget; otherwise the COG conversion is required.
                rows = self._sampled_rows(ds, f, win, out_h, factor, striped, level)
                if rows is None and need > self.budget.remaining:
                    raise ReadLimit("WINDOW_TOO_LARGE")
            src_t = ds.window_transform(win) @ Affine.scale(win.width / out_w, win.height / out_h)
            # v5.1: an undeclared NoData value would be averaged into the footprint edges - nearest then
            nodata = m.get("nodata")
            resamp = Resampling.nearest if nodata and kind == "z" else Resampling.average
            if rows is not None:
                a, mask = self._read_rows(ds, f, fid, win, rows, out_w, kind, resamp)
            elif kind == "z":
                a, mask = ds.read(1, window=win, out_shape=(out_h, out_w), masked=True,
                                  resampling=resamp), None
            else:
                bands = [1, 2, 3] if ds.count >= 3 else [1, 1, 1]
                a = ds.read(bands, window=win, out_shape=(3, out_h, out_w), resampling=Resampling.average)
                mask = ds.read_masks(1, window=win, out_shape=(out_h, out_w))
            if kind == "z":
                src = a.astype("float32").filled(np.nan)
                src[_nodata_mask(src, nodata)] = np.nan  # huge magnitudes / the undeclared NoData value
                src = src * float(ds.scales[0] or 1.0) + float(ds.offsets[0] or 0.0)
                dst = np.full(shape, np.nan, dtype="float32")
            else:
                a = a.astype("float32")
                if ds.dtypes[0] != "uint8":  # 16-bit imagery: 2-98 % stretch to 8 bit
                    valid = mask > 0
                    for b in range(3):
                        vals = a[b][valid]
                        if vals.size:
                            lo, hi = np.percentile(vals, [2, 98])
                            a[b] = np.clip((a[b] - lo) / max(hi - lo, 1e-6) * 255.0, 0, 255)
                a[:, mask == 0] = np.nan
                src = a
                dst = np.full((3, *shape), np.nan, dtype="float32")
            reproject(source=src, destination=dst, src_transform=src_t, src_crs=ds.crs, dst_transform=transform,
                      dst_crs=collar_crs, src_nodata=np.nan, dst_nodata=np.nan, resampling=Resampling.bilinear)
        err = self.rio.error_of(f)
        if isinstance(err, ReadLimit):
            raise err
        cov = float(np.isfinite(dst if kind == "z" else dst[0]).mean())
        return dst, cov

    def _sampled_rows(self, ds, f, win, out_h: int, factor: float, striped: bool, level: int) -> list[int] | None:
        """Source rows (one per output row, at the cell centres) for a row-sampled read of a striped
        raster without overviews, or None when it would not save reading (dense rows, tall strips) or
        its ranges would not fit the read budget."""
        if not striped or level > 1 or factor < 2 or not self.cfg.get("row_sampling", True):
            return None
        rows = sorted({int(win.row_off + min(win.height - 1, math.floor((i + 0.5) * win.height / out_h)))
                       for i in range(out_h)})
        if len(rows) != out_h:
            return None
        bh = max(1, int(ds.block_shapes[0][0]))
        strips = len({r // bh for r in rows})
        strip_bytes = (f.size or 0) * bh / max(1, ds.height)
        chunk = self.cfg.get("row_sample_chunk_kb", 64) * 1024
        need = strips * (strip_bytes + 2 * chunk)
        whole = (f.size or 0) * win.height / max(1, ds.height)
        if need > self.budget.remaining or need > 0.5 * whole:
            return None
        return rows

    def _read_rows(self, ds, f, fid: str, win, rows: list[int], out_w: int, kind: str, resampling=None):
        """Row-sampled read: each output row is one source row of the window, averaged along the row;
        the strips are fetched in small ranges. Returns (array, validity mask or None)."""
        import rasterio.windows as rw
        from rasterio.enums import Resampling

        z = kind == "z"
        bands = 1 if z else ([1, 2, 3] if ds.count >= 3 else [1, 1, 1])
        with self.rio.reader(f).small_chunks(int(self.cfg.get("row_sample_chunk_kb", 64)) * 1024):
            parts = [ds.read(bands, window=rw.Window(win.col_off, r, win.width, 1),
                             out_shape=(1, out_w) if z else (3, 1, out_w), masked=True,
                             resampling=Resampling.average if resampling is None else resampling) for r in rows]
        a = np.ma.concatenate(parts, axis=0 if z else 1)
        del parts
        self.meta[fid]["row"]["read_mode"] = {
            "mode": "ROW_SAMPLED", "rows_read": len(rows), "window_rows": int(win.height),
            "note": "striped raster without overviews: one source row per terrain cell row (averaged along "
                    "the row), read in small ranges; a COG would allow fully averaged windows"}
        if z:
            return a, None
        mask = (~np.ma.getmaskarray(a[0])).astype("uint8") * 255
        return np.ma.getdata(a), mask

    def _read_failed(self, fid: str, name: str, exc: BaseException, notes: list[str]) -> None:
        """A read that failed for another reason than a read limit: a Google Drive error is reported as
        such (status, reason), anything else by its exception class."""
        err = self.rio.error_of(self.meta[fid]["sf"])
        if err is not None and err.__class__.__name__ == "SourceAccessError":
            d = dict(getattr(err, "detail", None) or {})
            notes.append(f"{name}: Google Drive {err.code} (HTTP {d.get('http_status')} {d.get('reason') or ''})")
            row = self.meta[fid]["row"]
            row.update(status="ACCESS_ERROR", note=notes[-1], access={**d, "code": err.code, "message": err.message})
        else:
            notes.append(f"{name}: read failed ({type(exc).__name__})")

    def mosaic(self, layers: list[str], aoi, transform, shape, collar_crs, kind: str, used: list[str],
               notes: list[str]):
        out = None
        for fid in layers[: int(self.cfg.get("max_tiles_per_layer", 4))]:
            name = self.meta[fid]["sf"].name
            try:
                arr, cov = self.read_layer(fid, aoi, transform, shape, collar_crs, kind)
            except Exception as exc:  # noqa: BLE001 - classified below
                # a limit hit inside a GDAL read surfaces as RasterioIOError: report the reader's own code
                err = self.rio.error_of(self.meta[fid]["sf"])
                lim = exc if isinstance(exc, ReadLimit) else err if isinstance(err, ReadLimit) else None
                if lim is None:
                    self._read_failed(fid, name, exc, notes)
                    continue
                exc = lim
                if exc.code == "CANCELLED":
                    raise
                self.note_limit(exc.code)
                notes.append(f"{name}: {exc.code}")
                row = self.meta[fid]["row"]
                row["note"] = (
                    f"{exc.code}: the area window needs more than the remaining read budget "
                    f"({self.budget.remaining // 1048576} MB) - add internal overviews (COG) to this raster"
                    if exc.code == "WINDOW_TOO_LARGE" else f"{exc.code} while reading")
                hint = (row.get("layout") or {}).get("cog_hint")
                if exc.code == "WINDOW_TOO_LARGE" and hint and hint not in self.res.hints:
                    self.res.hints.append(f"{name}: {hint}")
                continue
            if arr is None or cov == 0:
                continue
            used.append(name)
            if out is None:
                out = arr
            else:  # virtual mosaic: a later (coarser/second) tile fills only what is still empty
                gap = ~np.isfinite(out if kind == "z" else out[0])
                if kind == "z":
                    out[gap] = arr[gap]
                else:
                    out[:, gap] = arr[:, gap]
            if np.isfinite(out if kind == "z" else out[0]).all():
                break
        return out

    # .................................................................. patches
    def build(self) -> TerrainResult:
        from rasterio.crs import CRS

        t0 = time.monotonic()
        res = self.res
        c = self.collars
        has_xy = c["Easting"].notna() & c["Northing"].notna() if len(c) else pd.Series(dtype=bool)
        pts = [(h, float(e), float(n), (float(z) if pd.notna(z) and src_measured else None))
               for h, e, n, z, src_measured in zip(c.loc[has_xy, "Hole_ID"], c.loc[has_xy, "Easting"],
                                                    c.loc[has_xy, "Northing"], c.loc[has_xy, "Elevation"],
                                                    c.loc[has_xy, "Elevation_Source"].isin(["SURVEY_MEASURED"]))] \
            if len(c) else []
        collar_crs = None
        if self.crs_info.get("status") in CONFIRMED_CRS and self.crs_info.get("epsg"):
            try:
                collar_crs = CRS.from_epsg(int(self.crs_info["epsg"]))
            except Exception:
                collar_crs = None
        res.collar_crs = {"status": self.crs_info.get("status"), "epsg": self.crs_info.get("epsg"),
                          "usable": collar_crs is not None,
                          "vertical_datum": self.crs_info.get("vertical") or None}

        rasters = self.inventory()
        if not rasters:
            res.status = "NO_TERRAIN"
            res.message = "No DEM/DTM/DSM or orthophoto raster was found in the project folder."
            return self._done(t0)
        self.phase("terrain_inspect")
        # v5.1: DEM candidates first (inventory order), each kind with its own inspection count and read budget;
        # a raster that needs no read (derived by name, unsupported format) never takes an inspection slot
        limit = int(self.cfg.get("max_rasters_inspected", 16))
        limit_dem = int(self.cfg.get("max_dem_inspected", 8))
        n_dem = n_other = 0
        for k, f in enumerate(rasters):
            self.progress(f"{k + 1}/{len(rasters)}")
            if self.tier.get(f.file_id) == 6 and not self.roles.get(f.file_id):
                res.rasters.append(self.inspect(f, collar_crs, pts))
                continue
            elev = self.elevation_candidate(f)
            if elev:
                n_dem += 1
            else:
                n_other += 1
            if (n_dem > limit_dem) if elev else (n_other > limit):
                nrole, basis = name_role(f)
                res.rasters.append({"file_id": f.file_id, "name": f.name, "path": f.path,
                                    "size_mb": round((f.size or 0) / 1048576, 1), "name_role": nrole or "",
                                    "name_basis": basis, "status": "NOT_INSPECTED_LIMIT", "role": "",
                                    "content": "", "alignment": "", "used_for": [], "sidecars": [],
                                    "tier": self.tier.get(f.file_id),
                                    "note": (f"only the first {limit_dem} DEM/DSM candidates are inspected per run"
                                             if elev else f"only the first {limit} other rasters are inspected per "
                                                          "run (DEM candidates are inspected first)")})
                continue
            res.rasters.append(self.inspect(f, collar_crs, pts, "dem_inspect" if elev else "ortho_inspect"))

        self._resolve_repository(collar_crs)
        _prefer_optimised(res.rasters)
        _prefer_cog_equivalent(res.rasters)
        usable = [r for r in res.rasters if r["status"] == "OK" and r["role"] and r["alignment"] in ALIGNED
                  and r["collars_in_bounds"] > 0
                  and not (r.get("repository_match") in ("spatial", "similar") and not r.get("collars_valid"))]
        if collar_crs is None:
            res.status = "NOT_ALIGNED"
            sug = "; ".join(f"EPSG:{x['epsg']} ({x['collars_inside']}/{x['collars_total']} collars inside "
                            f"{', '.join(x['rasters'][:2])})" for x in res.crs_suggestions)
            res.message = ("Terrain rasters were found, but the collar coordinate system is not confirmed "
                           f"(CRS status: {self.crs_info.get('status') or 'UNKNOWN'}), so terrain cannot be "
                           "placed under the drillholes. Confirm the collar CRS"
                           + (f" - consistent with: {sug}" if sug else " in the schema mapping") + ".")
            return self._done(t0)
        if not usable:
            res.status = "NOT_ALIGNED"
            res.message = "No terrain raster both passed the content check and covers a collar in a known CRS."
            first = next((c for c in _candidates(res.rasters)), None)
            if first is not None:  # v5.1: the primary DEM candidate's first failed check, not a generic sentence
                res.message += f" Primary DEM {first['name']}: {_first_failure(first)}."
            return self._done(t0)

        self.phase("terrain_elevations")
        self._sample_collars(usable)
        self._patches(usable, pts, collar_crs)
        self.phase(None)
        if not res.patches and self.area_holes is not None and not any(g["selected"] for g in res.groups):
            res.status = "NOT_ALIGNED"
            res.message = "No collar of the selected area lies inside a terrain raster."
        elif not res.patches and (res.memory.get("status") == "RESOURCE_LIMIT" or self.overview_memory_stop):
            res.status = "RESOURCE_LIMIT"
            res.message = f"Terrain rasters cover the collars but were not read: {memory_text(res.memory)}."
        elif not res.patches:
            res.status = "NOT_ALIGNED"
            res.message = "Terrain rasters cover the collars, but no terrain could be read within the limits."
        elif not [p for p in res.patches if not p.get("overview")]:
            # v5.1: the coarse surface only - Generate's lightweight terrain (detail on area selection)
            ov = res.patches[0]
            res.status = "READY" if self.n_groups == 0 else "PARTIAL"
            res.message = (f"Overview terrain: DEM {', '.join(ov['dem'])} ({ov['cell']:.0f} m cells, shaded relief "
                           f"and elevation colours) around all {len(res.groups)} collar group(s)"
                           + ("; the selected area's detailed terrain could not be read" if self.n_groups else ""))
        else:
            areas = [p for p in res.patches if not p.get("overview")]
            real = [p for p in areas if not p["flat"]]
            res.status = "FLAT_ONLY" if not real else "READY" if len(real) == self.n_groups else "PARTIAL"
            res.message = "; ".join(
                f"{p['id']}: " + (f"DEM {', '.join(p['dem'])}" if p["dem"] else "no DEM (flat preview)")
                + (f" ({p['cell']:.1f} m cells)" if p["dem"] and p["cell"] >= 0.01 else "")
                + (f" + texture {', '.join(p['ortho'])}" if p["ortho"] else " (no orthophoto)")
                for p in areas)
            ov = next((p for p in res.patches if p.get("overview")), None)
            if ov is not None:
                res.message += f"; overview {ov['cell']:.0f} m cells"
            if len(areas) < self.n_groups:
                res.message += f"; {self.n_groups - len(areas)} collar group(s) without terrain"
        later = [g for g in res.groups if not g["selected"]]
        if later and not self.n_groups and res.patches:
            res.message += (f"; detailed terrain (and the orthophoto) of {len(later)} collar group(s) is read when "
                            "its area is selected")
        elif later:
            res.message += (f"; terrain of {len(later)} other collar group(s) is not loaded yet (Load terrain "
                            "for another area)")
        return self._done(t0)

    def _dist(self, collar_crs) -> float:
        d = float(self.cfg.get("cluster_distance_m", 3000))
        return d / 111320.0 if collar_crs is not None and collar_crs.is_geographic else d

    def _sample_collars(self, usable: list[dict]) -> None:
        """DEM value at every covered collar; vertical check per DEM against measured collars."""
        res = self.res
        tol = float(self.cfg.get("collar_dz_tolerance_m", 5))
        min_ref = int(self.cfg.get("min_reference_collars", 2))
        measured = {h: z for h, z, s in zip(self.collars["Hole_ID"], self.collars["Elevation"],
                                            self.collars["Elevation_Source"])
                    if pd.notna(z) and s == "SURVEY_MEASURED"} if len(self.collars) else {}
        dems = sorted([r for r in usable if r["role"] in ("dem", "dsm")],
                      key=lambda r: (r["role"] != "dem", self.meta[r["file_id"]]["res"]))
        # v5.0: no measured collar elevation anywhere in the model -> nothing to mix: DEM-derived for every hole
        # covered by a bare-earth DEM (a DSM includes vegetation / buildings: never used for this)
        none_measured = not measured and len(self.collars) > 0
        units_bad = ("ft", "foot", "feet", "us-ft", "us survey foot")
        for r in dems:
            valid = self.meta[r["file_id"]].get("valid", {})
            dz = [measured[h] - v for h, v in valid.items() if h in measured]
            if (r.get("units") or "").lower() in units_bad:
                status = "UNITS_INCOMPATIBLE"
            elif len(dz) >= min_ref:
                med = float(np.median(dz))
                mad = float(np.median(np.abs(np.asarray(dz) - med)))
                status = ("CONSISTENT_WITH_MEASURED_COLLARS" if abs(med) <= tol and mad <= tol else
                          "CONSTANT_OFFSET" if mad <= tol else "INCONSISTENT")
            elif r.get("vertical_datum") and res.collar_crs.get("vertical_datum") and \
                    str(r["vertical_datum"]).lower() == str(res.collar_crs["vertical_datum"]).lower():
                status = "STATED_COMPATIBLE"
            elif none_measured and r["role"] == "dem":
                status = "NO_SURVEYED_COLLARS"
            else:
                status = "UNVERIFIED"
            res.vertical.append({"file": r["name"], "role": r["role"], "reference_collars": len(dz),
                                 "median_dz_m": round(float(np.median(dz)), 2) if dz else None,
                                 "max_abs_dz_m": round(float(np.max(np.abs(dz))), 2) if dz else None,
                                 "status": status})
            r["vertical_status"] = status
            for h, v in valid.items():
                if h in res.samples:
                    continue  # the better DEM (DEM before DSM, finer first) already sampled it
                res.samples[h] = {"dem_z": round(v, 2), "file": r["name"], "role": r["role"],
                                  "vertical_status": status,
                                  "dz_m": round(measured[h] - v, 2) if h in measured else None}
                if h not in measured and status in USABLE_VERTICAL:
                    res.filled[h] = {"z": round(v, 2), "file": r["name"], "role": r["role"],
                                     "vertical_status": status}
                    if "collar elevation" not in r["used_for"]:
                        r["used_for"].append("collar elevation")
        if dems and not res.filled:
            missing = [h for h in self.collars["Hole_ID"] if h not in measured] if len(self.collars) else []
            if missing:
                res.hints.append("Collars without a measured elevation were not given a DEM elevation: the DEM's "
                                 "vertical datum could not be verified against measured collars "
                                 f"({', '.join(sorted({v['status'] for v in res.vertical}))}).")

    def _patches(self, usable: list[dict], pts, collar_crs) -> None:
        from affine import Affine

        res = self.res
        groups = _cluster([(p[0], p[1], p[2]) for p in pts], self._dist(collar_crs))
        max_p = int(self.cfg.get("max_patches", 6))
        covered = {h for r in usable for h in self.meta[r["file_id"]].get("valid", {})}
        # area-based loading: only the selected area's collar group(s) are read now (default: the
        # largest group); the others are listed and loaded on request ("Load terrain")
        sel = set(self.area_holes) if self.area_holes is not None else None
        # v5.1 lightweight first: with a usable DEM, Generate reads only the coarse (~20 m) surface over all
        # collars; the detailed area terrain and its orthophoto are read when an area is selected (config
        # terrain.initial_detail). Without a usable DEM (orthophoto only) the largest group is read as before.
        dems = [r for r in usable if r["role"] in ("dem", "dsm")]
        overview_on = bool(self.cfg.get("overview_enabled", True)) and bool(dems)
        detail_default = bool(self.cfg.get("initial_detail", False)) or not overview_on
        for gi, g in enumerate(groups[:max_p]):
            holes = sorted(pts[i][0] for i in g)
            chosen = (gi == 0 and detail_default) if sel is None else bool(sel & set(holes))
            res.groups.append({"id": f"T{gi + 1}", "holes": holes, "selected": chosen,
                               "covered": sum(1 for h in holes if h in covered), "loaded": False})
        self.n_groups = sum(1 for g in res.groups if g["selected"])
        unit = 1 / 111320.0 if collar_crs.is_geographic else 1.0
        release_memory()  # inspection buffers go before the grids are allocated
        plan = memory_plan(self.cfg, max(1, self.n_groups), memory_mb()[0])
        res.memory = plan
        if plan["status"] == "RESOURCE_LIMIT":
            self._memory_stop(usable, plan)
            return
        if plan["status"] == "REDUCED":
            res.hints.append(f"Terrain grid reduced to {plan['grid']} x {plan['grid']} vertices (requested "
                             f"{plan['grid_requested']}) to stay within memory: {memory_text(plan)}.")
        gmax = plan["grid"]
        ov = None
        if overview_on and plan["status"] in ("OK", "REDUCED", "NOT_MEASURED"):
            self.phase("terrain_dem")
            ov = self._overview(usable, pts, collar_crs, unit, plan)  # the coarse surface first
        # v4.6: target cell size for the selected area (config terrain.target_cell_m), never finer than
        # the finest DEM in the collar CRS (no invented detail) and never more vertices than the plan
        same = [self.meta[r["file_id"]]["res"] for r in usable
                if r["role"] in ("dem", "dsm") and r["alignment"] == "SAME_CRS"]
        min_cell = max(float(self.cfg.get("target_cell_m", 3.0)) * unit, min(same) if same else 0.0)
        for gi, g in enumerate(groups[:max_p]):
            if not res.groups[gi]["selected"]:
                continue
            rss = memory_mb()[0]
            lim = plan["limit_mb"]
            if lim is not None and rss is not None and rss > lim - plan["gdal_cache_mb"]:
                plan.update(status="RESOURCE_LIMIT_PARTIAL", rss_mb=rss)
                res.groups[gi]["note"] = f"MEMORY_LIMIT: {memory_text(plan)}"
                res.hints.append(f"Terrain of the remaining collar group(s) was not read: {memory_text(plan)}.")
                break
            self.progress(f"patch {gi + 1}/{min(len(groups), max_p)}")
            members = [pts[i] for i in g]
            xs, ys = [p[1] for p in members], [p[2] for p in members]
            span = max(max(xs) - min(xs), max(ys) - min(ys))
            margin = max(float(self.cfg.get("margin_m", 250)) * unit, 0.15 * span)
            minsize = float(self.cfg.get("min_patch_size_m", 600)) * unit
            x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin
            if x1 - x0 < minsize:
                cx = (x0 + x1) / 2
                x0, x1 = cx - minsize / 2, cx + minsize / 2
            if y1 - y0 < minsize:
                cy = (y0 + y1) / 2
                y0, y1 = cy - minsize / 2, cy + minsize / 2
            cell = max(max(x1 - x0, y1 - y0) / gmax, min_cell)
            nx, ny = max(2, math.ceil((x1 - x0) / cell)), max(2, math.ceil((y1 - y0) / cell))
            x1, y0 = x0 + nx * cell, y1 - ny * cell
            aoi = (x0, y0, x1, y1)
            transform = Affine(cell, 0, x0, 0, -cell, y1)
            holes = {p[0] for p in members}

            def covering(roles):
                cands = [r for r in usable if r["role"] in roles and
                         any(h in self.meta[r["file_id"]].get("valid", {}) for h in holes)]
                return sorted(cands, key=lambda r: (roles.index(r["role"]),
                                                    -sum(1 for h in holes if h in self.meta[r["file_id"]]
                                                         .get("valid", {})),
                                                    self.meta[r["file_id"]]["res"],
                                                    (r.get("layout") or {}).get("range_reads") != "efficient"))
            notes: list[str] = []
            dem_used: list[str] = []
            dem_c = covering(["dem", "dsm"])
            best_role = dem_c[0]["role"] if dem_c else None
            self.phase("terrain_dem")
            with self.budget.purpose("dem_terrain"):
                z = self.mosaic([r["file_id"] for r in dem_c if r["role"] == best_role], aoi, transform, (ny, nx),
                                collar_crs, "z", dem_used, notes) if dem_c else None
            tex_used: list[str] = []
            tex_c = covering(["ortho"]) or covering(["hillshade"])
            self.phase("terrain_ortho")
            with self.budget.purpose("ortho_texture"):
                rgb = self.mosaic([r["file_id"] for r in tex_c], aoi, transform, (ny, nx), collar_crs, "rgb",
                                  tex_used, notes) if tex_c else None
            if z is None and rgb is None:
                continue
            for r in usable:
                if r["name"] in dem_used and "terrain geometry" not in r["used_for"]:
                    r["used_for"].append("terrain geometry")
                if r["name"] in tex_used and "terrain texture" not in r["used_for"]:
                    r["used_for"].append("terrain texture")
            measured_z = [p[3] for p in members if p[3] is not None]
            patch: dict[str, Any] = {
                "id": f"T{gi + 1}", "label": "", "holes": sorted(holes), "x0": x0 + cell / 2, "y0": y1 - cell / 2,
                "cell": cell, "nx": nx, "ny": ny, "flat": z is None,
                "flat_z": round(float(np.median(measured_z)), 2) if z is None and measured_z else None,
                "dem": dem_used, "dem_role": best_role if dem_used else None,
                "ortho": tex_used, "texture": (tex_c[0]["role"] if tex_used else None),
                "coverage_dem": round(float(np.isfinite(z).mean()), 3) if z is not None else 0.0,
                "coverage_texture": round(float(np.isfinite(rgb[0]).mean()), 3) if rgb is not None else 0.0,
                "notes": notes, "z": None, "rgb": None, "a": None, "hs": None}
            if z is not None:
                finite = np.isfinite(z)
                patch["z_min"], patch["z_max"] = round(float(np.nanmin(z)), 2), round(float(np.nanmax(z)), 2)
                patch["z"] = [round(float(v), 2) if ok else None for v, ok in zip(z.ravel(), finite.ravel())]
                patch["hs"] = _b64(_hillshade(z, cell / unit if unit != 1 else cell))
            if rgb is not None:
                ok = np.isfinite(rgb[0])
                patch["rgb"] = _b64(np.nan_to_num(np.moveaxis(rgb, 0, -1), nan=0).clip(0, 255).round())
                patch["a"] = _b64(ok.astype("uint8") * 255)
            res.patches.append(patch)
            res.groups[gi]["loaded"] = True
        if ov is not None:
            areas = [p for p in res.patches if not p.get("overview")]
            finest = min((p["cell"] for p in areas), default=None)
            if finest is not None and ov["cell"] <= 1.5 * finest and len(areas) >= self.n_groups \
                    and self.n_groups == len(res.groups):
                return  # the detailed patches already cover every collar group at this resolution
            self._mask_under(ov, areas)
            res.patches.append(ov)
            for r in usable:
                if r["name"] in ov["dem"] and "terrain geometry" not in r["used_for"]:
                    r["used_for"].append("terrain geometry")
                if r["name"] in ov["ortho"] and "terrain texture" not in r["used_for"]:
                    r["used_for"].append("terrain texture")

    def _overview(self, usable: list[dict], pts, collar_crs, unit: float, plan: dict[str, Any]) -> dict | None:
        """Project overview terrain (v4.6; v5.1 read FIRST, the lightweight surface of Generate): the DEM around
        ALL collars at a coarse cell (config terrain.overview_cell_m, ~20 m) from the raster overviews or
        row-sampled strips, under the DEM-terrain read budget. Shaded relief and elevation colours are drawn from
        it; no orthophoto is draped on it. Returns the patch (cells under detailed patches are masked later)."""
        from affine import Affine

        cfg, res = self.cfg, self.res
        dems = [r for r in usable if r["role"] in ("dem", "dsm")]
        if not dems or not pts:
            return None
        n_max = int(cfg.get("overview_max_cells", 400))
        xs, ys = [p[1] for p in pts], [p[2] for p in pts]
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        margin = max(float(cfg.get("overview_margin_m", 1000)) * unit, 0.25 * span)
        x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin
        cell = max(float(cfg.get("overview_cell_m", 20.0)) * unit, max(x1 - x0, y1 - y0) / n_max)
        # v5.1: the memory need is the ACTUAL grid's (GRID_BYTES_PER_CELL already counts the reprojection sources,
        # mask, hillshade and payload); with too little headroom the overview gets coarser cells instead of
        # disappearing, and is skipped only when even a MIN_GRID-cell side does not fit
        head = plan.get("headroom_mb")
        cells = math.ceil((x1 - x0) / cell) * math.ceil((y1 - y0) / cell)
        if head is not None and head * 1048576 < GRID_BYTES_PER_CELL * cells:
            fit = max(0.0, head) * 1048576 / GRID_BYTES_PER_CELL  # cells that fit
            coarser = cell * math.sqrt(cells / fit) if fit > 0 else float("inf")
            while fit > 0 and math.ceil((x1 - x0) / coarser) * math.ceil((y1 - y0) / coarser) > fit:
                coarser *= 1.01  # whole rows / columns: grow until the rounded grid fits too
            if max(x1 - x0, y1 - y0) / coarser < MIN_GRID:
                txt = memory_text(plan)
                self.overview_memory_stop = True
                for r in dems:
                    r["note"] = (r.get("note") + "; " if r.get("note") else "") + f"MEMORY_LIMIT: overview not read - {txt}"
                res.hints.append(f"Overview terrain not read: not enough memory headroom ({txt}).")
                return None
            res.hints.append(f"Overview terrain coarsened from {cell / unit if unit != 1 else cell:.0f} m to "
                             f"{coarser / unit if unit != 1 else coarser:.0f} m cells to stay within memory "
                             f"({memory_text(plan)}).")
            cell = coarser
        nx, ny = max(2, math.ceil((x1 - x0) / cell)), max(2, math.ceil((y1 - y0) / cell))
        x1, y0 = x0 + nx * cell, y1 - ny * cell
        best = sorted(dems, key=lambda r: (("dem", "dsm").index(r["role"]), -r.get("collars_valid", 0),
                                           self.meta[r["file_id"]]["res"]))
        used: list[str] = []
        notes: list[str] = []
        self.progress("overview")
        with self.budget.purpose("dem_terrain"):
            z = self.mosaic([r["file_id"] for r in best if r["role"] == best[0]["role"]], (x0, y0, x1, y1),
                            Affine(cell, 0, x0, 0, -cell, y1), (ny, nx), collar_crs, "z", used, notes)
        if z is None:
            res.hints.append("Overview terrain not read" + (f": {'; '.join(notes)}" if notes else "") + ".")
            return None
        zmin, zmax = float(np.nanmin(z)), float(np.nanmax(z))
        hs = _hillshade(z, cell / unit if unit != 1 else cell)
        finite = np.isfinite(z)
        # v5.2: the RGB orthophoto is draped on the overview at Generate (actual colours, same grid; detail on area
        # selection) - only when the memory headroom allows it and under the orthophoto texture read budget
        tex_used: list[str] = []
        rgb = self._overview_texture(usable, (x0, y0, x1, y1), Affine(cell, 0, x0, 0, -cell, y1), (ny, nx),
                                     collar_crs, plan, tex_used, notes)
        return {
            "id": "OV", "overview": True, "label": "Overview", "holes": sorted(p[0] for p in pts),
            "x0": x0 + cell / 2, "y0": y1 - cell / 2, "cell": cell, "nx": nx, "ny": ny, "flat": False, "flat_z": None,
            "dem": used, "dem_role": best[0]["role"], "ortho": tex_used, "texture": "ortho" if tex_used else None,
            "coverage_dem": round(float(finite.mean()), 3),
            "coverage_texture": round(float(np.isfinite(rgb[0]).mean()), 3) if rgb is not None else 0.0,
            "notes": notes, "z_min": round(zmin, 2), "z_max": round(zmax, 2), "_z": z, "_hs": hs, "_rgb": rgb}

    def _overview_texture(self, usable: list[dict], aoi, transform, shape, collar_crs, plan: dict[str, Any],
                          used: list[str], notes: list[str]):
        """The orthophoto on the overview grid (RGB values as colours only - never elevations), or None."""
        orthos = [r for r in usable if r["role"] == "ortho"]
        if not orthos or not bool(self.cfg.get("overview_texture", True)):
            return None
        need_mb = TEXTURE_BYTES_PER_CELL * shape[0] * shape[1] / 1048576
        lim = plan.get("limit_mb")
        if lim is not None:
            # the DEM overview read just ended (its datasets are closed): hand its freed heap pages back before
            # measuring, so the check sees what is really in use, not the read's high-water mark
            from ..util import release_memory

            release_memory()
        rss = memory_mb()[0]
        if lim is not None and rss is not None:
            head = lim - rss - float(plan.get("gdal_cache_mb") or 0) - float(self.cfg.get("memory_reserve_mb", 24))
            if head < need_mb:
                for r in orthos:
                    r["note"] = (r.get("note") + "; " if r.get("note") else "") + \
                        f"MEMORY_LIMIT: not draped on the overview - {need_mb:.0f} MB needed, {max(0.0, head):.0f} MB " \
                        f"free ({rss:.0f} MB in use, limit {lim:.0f} MB)"
                self.res.hints.append(f"Orthophoto not draped on the overview terrain: {need_mb:.0f} MB needed, "
                                      f"{max(0.0, head):.0f} MB of memory headroom (elevation colours shown instead).")
                return None
        best = sorted(orthos, key=lambda r: (-int(r.get("collars_in_bounds") or 0),
                                             (r.get("layout") or {}).get("range_reads") != "efficient",
                                             self.meta[r["file_id"]]["res"]))
        self.phase("terrain_ortho")
        self.progress("overview texture")
        k = len(notes)
        with self.budget.purpose("ortho_texture"):
            rgb = self.mosaic([r["file_id"] for r in best], aoi, transform, shape, collar_crs, "rgb", used, notes)
        if rgb is None:  # stated on the orthophoto itself, never shown as "area not selected"
            why = "; ".join(notes[k:]) or "no orthophoto values over the overview"
            for r in orthos:
                r["note"] = (r.get("note") + "; " if r.get("note") else "") + f"UNREADABLE: not draped on the overview - {why}"
        return rgb

    @staticmethod
    def _mask_under(ov: dict, areas: list[dict]) -> None:
        """Overview cells under a detailed patch are left empty (no overlapping surfaces); grids serialised."""
        z, cell, nx, ny = ov.pop("_z"), ov["cell"], ov["nx"], ov["ny"]
        hs = ov.pop("_hs")
        rgb = ov.pop("_rgb", None)
        x0, y1 = ov["x0"] - cell / 2, ov["y0"] + cell / 2
        cols = x0 + (np.arange(nx) + 0.5) * cell
        rows = y1 - (np.arange(ny) + 0.5) * cell
        for p in areas:
            if p.get("flat"):
                continue
            left, top = p["x0"] - p["cell"] / 2, p["y0"] + p["cell"] / 2
            right, bottom = left + p["nx"] * p["cell"], top - p["ny"] * p["cell"]
            ic = (cols > left + cell) & (cols < right - cell)
            ir = (rows > bottom + cell) & (rows < top - cell)
            z[np.ix_(ir, ic)] = np.nan
            if rgb is not None:
                rgb[:, ir[:, None] & ic[None, :]] = np.nan
        finite = np.isfinite(z)
        ov["z"] = [round(float(v), 2) if ok else None for v, ok in zip(z.ravel(), finite.ravel())]
        ov["rgb"], ov["a"], ov["hs"] = None, None, _b64(hs)
        if rgb is not None:
            ok = np.isfinite(rgb[0]) & finite
            ov["rgb"] = _b64(np.nan_to_num(np.moveaxis(rgb, 0, -1), nan=0).clip(0, 255).round())
            ov["a"] = _b64(ok.astype("uint8") * 255)

    def _memory_stop(self, usable: list[dict], plan: dict[str, Any]) -> None:
        """Not enough memory for any terrain grid: report it on every usable raster (RESOURCE_LIMIT)."""
        txt = memory_text(plan)
        for r in usable:
            r["note"] = f"MEMORY_LIMIT: not read - {txt}"
        self.res.hints.append(f"Terrain was not read to protect the drillhole model from running out of memory "
                              f"({txt}). The drillhole model is complete; retry terrain later (Load terrain) or "
                              f"use a larger instance (only with approval).")

    def _done(self, t0: float) -> TerrainResult:
        self.phase(None)
        res = self.res
        for r in res.rasters:  # v5.1: Drive bytes per raster (inspection, sampling and terrain reads together)
            r["bytes_read_mb"] = round(self.budget.by_file.get(r["file_id"], 0) / 1048576, 2)
        res.selection = selection_reasons(res.rasters)
        res.bytes_read = self.budget.used
        res.requests = self.budget.requests
        res.seconds = time.monotonic() - t0
        res.budgets = self.budget.report()
        res.dem_candidates = dem_candidates(res.rasters, int(self.cfg.get("dem_candidates_reported", 8)))
        self._collar_report()
        res.statuses = terrain_statuses(res)
        res.alignment = ortho_alignment(res)
        if any(r["name"].lower().endswith(".ecw") for r in res.rasters):
            from .capability import ecw_capability

            res.ecw = {k: v for k, v in ecw_capability().items() if k != "cache_max_mb"}
        self.rio.close()
        return res

    def _collar_report(self) -> None:
        """v5.1: every collar's elevation decision - coordinates, DEM coverage, original elevation, sampled DEM
        elevation, vertical-datum check, final source and why no DEM value was used. Measured elevations are
        never replaced and nothing is filled where the DEM has no valid value."""
        c, res = self.collars, self.res
        if c is None or not len(c):
            return
        dem_ok = [r for r in res.rasters if r.get("role") in ("dem", "dsm") and r.get("status") == "OK"
                  and r.get("alignment") in ALIGNED]
        cands = res.dem_candidates or dem_candidates(res.rasters)
        no_dem = (f"no validated DEM - {cands[0]['name']}: {cands[0]['reason']}" if cands else
                  "no DEM/DTM raster was found")
        crs_ok = bool(res.collar_crs.get("usable"))
        out = []
        for h, e, n, z, src in zip(c["Hole_ID"], c["Easting"], c["Northing"], c["Elevation"], c["Elevation_Source"]):
            has_xy = pd.notna(e) and pd.notna(n)
            measured = pd.notna(z) and src == "SURVEY_MEASURED"
            s, f = res.samples.get(h), res.filled.get(h)
            inside = any(h in self.meta.get(r["file_id"], {}).get("inside", ()) for r in dem_ok)
            coverage = ("NO_XY" if not has_xy else "VALID" if s else "NODATA" if inside else
                        "OUTSIDE" if dem_ok else "NOT_CHECKED")
            if measured:
                final, fz, why = "SURVEY_MEASURED", float(z), ""
            elif f:
                final, fz, why = "DEM_DERIVED", f["z"], ""
            else:
                final, fz = "NONE", None
                why = ("no collar coordinates" if not has_xy else
                       "collar CRS not confirmed" if not crs_ok else
                       no_dem if not dem_ok else
                       "outside every validated DEM" if coverage == "OUTSIDE" else
                       "the DEM has no valid value (NoData) at this collar" if coverage == "NODATA" else
                       f"vertical datum not verified ({s['vertical_status']})" if s else "not sampled")
            out.append({"hole": str(h), "easting": float(e) if has_xy else None,
                        "northing": float(n) if has_xy else None, "coverage": coverage,
                        "original_elevation": round(float(z), 2) if pd.notna(z) else None,
                        "original_source": src if isinstance(src, str) else "",
                        "sampled_elevation": s["dem_z"] if s else None, "dem_file": s["file"] if s else None,
                        "vertical_status": s["vertical_status"] if s else None, "dz_m": s.get("dz_m") if s else None,
                        "final_source": final, "final_elevation": None if fz is None else round(float(fz), 2),
                        "reason": why})
        res.collar_elevations = out


_OPT_SUFFIX = re.compile(r"[\s_\-.]*(cog|cloud[\s_\-]*optimi[sz]ed|optimi[sz]ed)$", re.I)


def _stem_key(name: str) -> str:
    stem = re.sub(r"\.(tif|tiff|img|vrt|ecw|jp2)$", "", (name or "").strip(), flags=re.I)
    return _OPT_SUFFIX.sub("", stem).lower()


def _prefer_optimised(rasters: list[dict[str, Any]]) -> None:
    """v5.0: an optimised derivative (tiled + overviews, e.g. "<name>_COG.tif") prepared once in Drive is used
    instead of the original it was made from - the original is listed, not read (no repeated conversion)."""
    ok = [r for r in rasters if r.get("status") == "OK" and r.get("role")]
    best: dict[tuple, dict] = {}
    for r in ok:
        if (r.get("layout") or {}).get("range_reads") == "efficient":
            best.setdefault((_stem_key(r["name"]), r["role"]), r)
    for r in ok:
        alt = best.get((_stem_key(r["name"]), r["role"]))
        if alt is not None and alt is not r and (r.get("layout") or {}).get("range_reads") != "efficient":
            r.update(status="SUPERSEDED_BY_OPTIMISED", note=f"the optimised copy {alt['name']} (tiled, overviews) is "
                                                            "read instead of this file")


_COG_NOISE = re.compile(r"(cog|cloud|optimi[sz]ed|rgb|ortho(?:photo|mosaic|image)?|mosaic|converted|jpeg|"
                        r"deflate|lzw|tif+|ecw|v\d+|\d{1,2}cm|final)", re.I)


def _cog_key(name: str) -> str:
    """Name stem without format / product words: "<P>_Orthophoto.ecw" and "<P>_Orthophoto_RGB_COG.tif" match."""
    stem = re.sub(r"\.(tif|tiff|ecw|jp2|img|vrt)$", "", (name or "").strip(), flags=re.I)
    return re.sub(r"[^a-z0-9]+", "", _COG_NOISE.sub(" ", stem).lower())


def _prefer_cog_equivalent(rasters: list[dict[str, Any]]) -> None:
    """v5.2: a Cloud Optimized GeoTIFF equivalent of an ECW orthophoto (converted ONCE in an authorised cloud environment
    and placed in Drive with the user's approval - docs/ecw_conversion.md) is used instead of the ECW - also when native ECW decoding is
    available. Equivalence needs the same name stem (format / product words removed) and a COG that passed the
    RGB content check; the ECW is listed (SUPERSEDED_BY_COG), never converted again."""
    cogs = [r for r in rasters if r.get("status") == "OK" and r.get("role") == "ortho"
            and (r.get("layout") or {}).get("range_reads") == "efficient"]
    for r in rasters:
        if not r["name"].lower().endswith(".ecw") or r.get("status") == "SUPERSEDED_BY_COG":
            continue
        key = _cog_key(r["name"])
        alt = next((c for c in cogs if key and _cog_key(c["name"]) == key), None)
        if alt is None:
            continue
        r.update(status="SUPERSEDED_BY_COG", role="", note=f"its Cloud Optimized GeoTIFF equivalent {alt['name']} "
                                                            "(same name stem; RGB content and range-read layout "
                                                            "checked) is used instead - this ECW is not opened and "
                                                            "not converted")
        alt["equivalent_of"] = r["name"]


def ortho_alignment(res: "TerrainResult") -> list[dict[str, Any]]:
    """v5.2: alignment of each draped orthophoto with the DEM terrain - CRS, extent, pixel size, dimensions,
    RGB bands, NoData / alpha, overlap, orientation and the terrain patch it is draped on (checks only)."""
    dems = [r for r in res.rasters if "terrain geometry" in (r.get("used_for") or [])]
    out = []
    for r in res.rasters:
        if "terrain texture" not in (r.get("used_for") or []) or r.get("role") != "ortho":
            continue
        d = dems[0] if dems else {}
        rb, db = r.get("bounds"), d.get("bounds")
        overlap = None
        if rb and db and r.get("crs") == d.get("crs"):
            w = max(0.0, min(rb[2], db[2]) - max(rb[0], db[0]))
            h = max(0.0, min(rb[3], db[3]) - max(rb[1], db[1]))
            area = (rb[2] - rb[0]) * (rb[3] - rb[1])
            overlap = round(w * h / area, 3) if area > 0 else None
        patches = [p for p in res.patches if r["name"] in (p.get("ortho") or [])]
        cov = [p.get("coverage_texture") for p in patches if p.get("coverage_texture") is not None]
        checks = {
            "crs": {"ok": bool(r.get("crs")) and r.get("alignment") in ALIGNED, "ortho": r.get("crs"),
                    "dem": d.get("crs"), "mode": r.get("alignment")},
            "extent": {"ok": overlap is None or overlap > 0, "ortho": rb, "dem": db, "overlap_of_ortho": overlap},
            "pixel_size": {"ok": bool(r.get("res")), "ortho_m": r.get("res"), "dem_m": d.get("res"),
                           "drape_cell_m": [round(p["cell"], 3) for p in patches]},
            "dimensions": {"ok": bool(r.get("width") and r.get("height")), "width": r.get("width"),
                           "height": r.get("height")},
            "rgb_bands": {"ok": (r.get("bands") or 0) >= 3 and r.get("content") in ("rgb", "rgb_like", "rgba", "rgb_alpha")
                          or (r.get("bands") or 0) >= 3, "bands": r.get("bands"), "dtype": r.get("dtype"),
                          "content": r.get("content")},
            "nodata_alpha": {"ok": True, "nodata": r.get("nodata"), "alpha": (r.get("bands") or 0) >= 4},
            "overlap": {"ok": bool(cov) and max(cov) > 0, "texture_coverage": cov},
            "orientation": {"ok": r.get("north_up", True), "north_up": r.get("north_up")},
            "terrain": {"ok": bool(patches), "patches": [p["id"] for p in patches]}}
        out.append({"file": r["name"], "dem": d.get("name"), "ok": all(c["ok"] for c in checks.values()),
                    "checks": checks})
    return out


def early_footprints(connector, files: list[SourceFile], candidates: list[SourceFile],
                     points: list[tuple[float, float]], max_rasters: int = 3, max_mb: float = 16.0,
                     max_seconds: float = 20.0, cancelled: Callable[[], bool] | None = None) -> list[dict[str, Any]]:
    """v5.0 precheck, before the long pXRF reading: the header only (CRS, bounds - range reads, a few KB to a
    few MB) of up to `max_rasters` candidate DEMs, and how many collars fall inside each footprint when the
    collar numbers are read in that DEM's CRS. This is the evidence offered with the ONE collar-CRS question
    at the start - a numeric check, never applied by itself and never proof of the survey's CRS. A header
    that cannot be read is reported as not checked, never as "no coverage"."""
    if not points or not candidates:
        return []
    budget = ReadBudget(int(max_mb * 1048576), max_seconds, cancelled)
    rio = DriveRasterIO(connector, budget, cache_mb=4, chunk_kb=256, readahead=1)
    out: list[dict[str, Any]] = []
    try:
        with gdal_env():
            for sf in candidates[:max_rasters]:
                rec: dict[str, Any] = {"raster": sf.name, "epsg": None, "collars_inside": 0,
                                       "collars_total": len(points), "status": "NOT_CHECKED"}
                try:
                    with rio.open(sf, siblings(files, sf)) as ds:
                        crs, b = ds.crs, ds.bounds
                    epsg = crs.to_epsg() if crs is not None else None
                    inside = sum(1 for x, y in points if b.left <= x <= b.right and b.bottom <= y <= b.top)
                    rec.update(epsg=int(epsg) if epsg else None, collars_inside=inside,
                               status="CHECKED" if epsg else "NO_EPSG")
                except ReadLimit as exc:
                    rec["status"] = exc.code
                    out.append(rec)
                    break  # the precheck's own small budget is spent: the terrain stage checks the rest
                except Exception as exc:  # noqa: BLE001 - one unreadable header never stops the import
                    rec["status"] = "HEADER_UNREADABLE"
                    log.info("early footprint header=unreadable exception=%s", type(exc).__name__)
                out.append(rec)
    finally:
        rio.close()
    return out


def early_crs_candidates(footprints: list[dict[str, Any]], source_text: str | None = None) -> list[dict[str, Any]]:
    """EPSG codes worth offering in the early question: the CRS of each checked DEM inside whose footprint
    collars fall (most collars first). `consistent_with_source_text` says whether the collar table's own CRS
    words (e.g. a UTM zone) agree."""
    by: dict[int, dict[str, Any]] = {}
    for f in footprints:
        if f.get("status") != "CHECKED" or not f.get("collars_inside"):
            continue
        c = by.setdefault(f["epsg"], {"epsg": f["epsg"], "rasters": [], "collars_inside": 0,
                                      "collars_total": f["collars_total"],
                                      "consistent_with_source_text": _zone_consistent(source_text, f["epsg"]),
                                      "basis": "collar coordinates fall inside the DEM footprint when read in its "
                                               "CRS (a numeric check, not evidence of the collar survey's CRS)"})
        c["rasters"].append(f["raster"])
        c["collars_inside"] = max(c["collars_inside"], f["collars_inside"])
    return sorted(by.values(), key=lambda c: -c["collars_inside"])


# ----------------------------------------------------------------------------- v5.1 DEM diagnostics
TIER_LABELS = {-2: "DEM chosen by the user", -1: "role set by the user", 0: "project-matched repository DEM",
               1: "project DEM/DTM", 2: "DSM", 3: "orthophoto", 4: "other raster", 5: "other repository raster",
               6: "not opened (derived by name / unsupported format)"}
# content / role checks a raster can fail after it was opened (it stays listed in its category, REJECTED)
REJECTED = ("NO_VALID_SAMPLE", "UNRECOGNISED_CONTENT", "DERIVED_PRODUCT", "GRAYSCALE_UNUSED", "RGB_RENDERING_NOT_ORTHO",
            "MULTISPECTRAL_NOT_RGB", "CONTENT_MISMATCH", "OVERRIDE_REJECTED_CONTENT", "ELEVATION_UNCONFIRMED")
# keys the page translates at run time (chk_<check>, bud_<purpose>, cst_<status>, tout_<status>)
DEM_CHECKS = ("listed", "format", "inspected", "access", "read_budget", "opened", "georeferenced", "crs",
              "collar_coverage", "content", "valid_at_collars", "selection", "vertical_datum", "range_reads",
              "terrain_read")
BUDGET_PURPOSES = ("dem_inspect", "collar_sampling", "dem_terrain", "ortho_inspect", "ortho_texture")
COLLAR_STATUSES = ("NOT_NEEDED", "RECOVERED", "PARTIAL", "NOT_RECOVERED", "NOT_CHECKED")
STATUS_EXTRA = ("COLLARS_ONLY", "AREA_NOT_SELECTED", "ORTHOPHOTO_CONVERSION_REQUIRED", "ECW_DECODER_UNAVAILABLE",
                "ECW_LICENCE_REQUIRED", "SUPERSEDED_BY_COG", "MEMORY_LIMIT")
_NOT_CHOSEN = ("NOT_SELECTED_AUTO", "NOT_SELECTED_BY_USER", "AMBIGUOUS_PROJECT_MATCH", "SUPERSEDED_BY_OPTIMISED",
               "IGNORED_BY_USER", "SUPERSEDED_BY_COG")
_LIMITS = ("READ_BUDGET_EXCEEDED", "TIME_LIMIT", "WINDOW_TOO_LARGE")


def _is_dem_candidate(r: dict[str, Any]) -> bool:
    t = r.get("tier")
    return ((t is not None and t <= 2 and r.get("user_role") not in ("ortho", "ignore"))
            or r.get("role") in ("dem", "dsm") or r.get("name_role") in ("dem", "dsm")
            or r.get("user_role") in ("dem", "dsm"))


def _candidates(rasters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """DEM/DTM/DSM candidates in priority order (the first is the primary DEM)."""
    c = [r for r in rasters if _is_dem_candidate(r)]
    return sorted(c, key=lambda r: (r.get("tier") if r.get("tier") is not None else 9))


def _dem_checks(r: dict[str, Any], other_used: bool = False) -> list[dict[str, Any]]:
    """The ordered checks of one DEM candidate, stopping at the first that failed (OK / WARNING / FAILED / N/A)."""
    st, al, note = r.get("status") or "", r.get("alignment") or "", r.get("note") or ""
    lay = r.get("layout") or {}
    out: list[dict[str, Any]] = []

    def add(key: str, status: str, detail: str = "") -> None:
        out.append({"check": key, "status": status, "detail": detail})
    add("listed", "OK", str(r.get("source") or ""))
    if st in ("DRIVER_UNAVAILABLE", "RUNTIME_UNSUPPORTED") + ECW_BLOCKED:
        add("format", "FAILED", note or st)
        return out
    if st == "DERIVED_PRODUCT" and not r.get("content"):
        add("format", "FAILED", note or st)
        return out
    if st == "NOT_INSPECTED_LIMIT":
        add("inspected", "FAILED", note or st)
        return out
    if st in ("ACCESS_ERROR", "UNREADABLE"):
        add("access", "FAILED", note or st)
        return out
    if st in _LIMITS and not r.get("content"):
        add("read_budget", "FAILED", note or st)
        return out
    add("opened", "OK", f"{r.get('driver') or ''} {r.get('width')} x {r.get('height')}, {r.get('bands')} band(s) "
                        f"{r.get('dtype') or ''}".strip())
    if st == "NOT_GEOREFERENCED":
        add("georeferenced", "FAILED", note or st)
        return out
    add("georeferenced", "OK", f"{r.get('res')} m cells")
    if al == "RASTER_CRS_MISSING":
        add("crs", "FAILED", "the raster states no CRS (no .prj sidecar either)")
        return out
    if al == "COLLAR_CRS_UNKNOWN":
        add("crs", "FAILED", "the collar CRS is not confirmed")
        return out
    if al == "TRANSFORM_FAILED":
        add("crs", "FAILED", f"{r.get('crs')} cannot be transformed from the collar CRS")
        return out
    add("crs", "OK", f"{r.get('crs')} ({al.lower().replace('_', ' ')})")
    if al == "NO_OVERLAP":
        add("collar_coverage", "FAILED", "no collar lies inside the raster bounds in the confirmed CRS")
        return out
    add("collar_coverage", "OK", f"{r.get('collars_in_bounds', 0)} collar(s) inside")
    smp = r.get("sample") or {}
    if st in REJECTED:
        add("content", "FAILED", note or st)
        return out
    add("content", "OK", f"{r.get('content')} (p2 {smp.get('p2')}, p98 {smp.get('p98')}, "
                         f"{smp.get('windows_with_data', '?')}/{smp.get('windows', '?')} windows with data)")
    if st in _LIMITS:
        add("read_budget", "FAILED", note or st)
        return out
    samp = r.get("sampling") or {}
    spatial = r.get("repository_match") in ("spatial", "similar")
    add("valid_at_collars", "OK" if r.get("collars_valid") else "FAILED" if spatial else "WARNING",
        f"{r.get('collars_valid', 0)} of {r.get('collars_in_bounds', 0)} collar(s) with a valid value"
        + (f"; sampling {samp.get('status')} after {samp.get('collars_sampled')}" if samp.get("status") not in
           (None, "OK") else ""))
    if spatial and not r.get("collars_valid"):
        return out
    if st in _NOT_CHOSEN:
        add("selection", "FAILED", note or st)
        return out
    vs = r.get("vertical_status")
    if vs:
        add("vertical_datum", "OK" if vs in USABLE_VERTICAL else "WARNING", vs)
    if lay:
        add("range_reads", "OK" if lay.get("range_reads") == "efficient" else "WARNING",
            f"{lay.get('kind')}" + (" - a Cloud Optimized GeoTIFF would read faster" if lay.get("cog_required") else "")
            + (f"; {r['read_mode']['mode']}" if isinstance(r.get("read_mode"), dict) else ""))
    used = r.get("used_for") or []
    if "terrain geometry" in used:
        add("terrain_read", "OK", ", ".join(used))
    elif any(c in note for c in ("MEMORY_LIMIT", "WINDOW_TOO_LARGE", "READ_BUDGET", "TIME_LIMIT")):
        add("terrain_read", "FAILED", note)
    elif other_used:
        add("terrain_read", "N/A", "another DEM was read for the terrain")
    elif used:
        add("terrain_read", "N/A", ", ".join(used))
    else:
        add("terrain_read", "FAILED", note or "no terrain grid was read from it in this run")
    return out


def _first_failure(r: dict[str, Any], other_used: bool = False) -> str:
    c = next((x for x in _dem_checks(r, other_used) if x["status"] == "FAILED"), None)
    return f"{c['check']} - {c['detail']}" if c else "no check failed"


def dem_candidates(rasters: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    """v5.1 diagnostics of every high-priority DEM candidate (metadata, reads, coverage, content, decision)."""
    cands = _candidates(rasters)
    used_any = any("terrain geometry" in (r.get("used_for") or []) for r in cands)
    out = []
    for k, r in enumerate(cands[:limit]):
        lay = r.get("layout") or {}
        used = r.get("used_for") or []
        other = used_any and "terrain geometry" not in used
        checks = _dem_checks(r, other)
        first = next((c for c in checks if c["status"] == "FAILED"), None)
        claims = r.get("name_claims") or {}
        out.append({
            "rank": k + 1, "file_id": r.get("file_id"), "name": r.get("name"), "path": r.get("path"),
            "source": r.get("source"), "repository_match": r.get("repository_match"), "tier": r.get("tier"),
            "tier_label": TIER_LABELS.get(r.get("tier"), ""), "size_mb": r.get("size_mb"), "driver": r.get("driver"),
            "width": r.get("width"), "height": r.get("height"), "bands": r.get("bands"), "dtype": r.get("dtype"),
            "layout": lay.get("kind"), "block": lay.get("block"), "overviews": r.get("overviews"),
            "compression": lay.get("compression"), "range_reads": lay.get("range_reads"),
            "cog_required": bool(lay.get("cog_required")), "cog_hint": lay.get("cog_hint"),
            "crs": r.get("crs"), "crs_source": r.get("crs_source"), "bounds": r.get("bounds"), "res": r.get("res"),
            "vertical": {"metadata": r.get("vertical_datum"), "name": claims.get("vertical"),
                         "check": (r.get("name_check") or {}).get("vertical"), "status": r.get("vertical_status")},
            "read_status": r.get("status"), "sampling": r.get("sampling"), "read_mode": r.get("read_mode"),
            "bytes_read_mb": r.get("bytes_read_mb"), "budget": r.get("budget"),
            "budget_remaining_mb": r.get("budget_remaining_mb"),
            "collars_in_bounds": r.get("collars_in_bounds", 0), "collars_valid": r.get("collars_valid", 0),
            "content": r.get("content"), "sample": r.get("sample") or {}, "status": r.get("status"),
            "outcome": raster_outcome(r), "used_for": used,
            "decision": "SELECTED" if used else "REJECTED" if first else "NOT_USED",
            "first_failed": first["check"] if first else None,
            "reason": (first["detail"] if first else ("used for " + ", ".join(used) if used else
                                                       "valid, not needed in this run")),
            "checks": checks})
    return out


def terrain_statuses(res: TerrainResult, collars: pd.DataFrame | None = None) -> dict[str, dict[str, Any]]:
    """v5.1: separate statuses - DEM, orthophoto, collar elevation recovery and the terrain itself."""
    rows = res.rasters
    cands = res.dem_candidates or dem_candidates(rows)
    prim = cands[0] if cands else None
    dem_rows = [r for r in rows if raster_role(r) in ("dem", "dsm")]
    dem = {"status": category_outcome(dem_rows, searched=True, search_complete=True), "file": prim and prim["name"],
           "first_failed": prim and prim["first_failed"], "reason": prim["reason"] if prim else "no DEM/DTM/DSM raster "
           "was found in the project folder or the configured DEM repositories"}
    if any("terrain geometry" in (r.get("used_for") or []) for r in dem_rows):
        dem["status"] = "LOADED"
    elif any("collar elevation" in (r.get("used_for") or []) for r in dem_rows):
        dem["status"] = "COLLARS_ONLY"
    orows = [r for r in rows if raster_role(r) == "ortho" or (r.get("conversion") or {}).get("code") ==
             "ORTHOPHOTO_CONVERSION_REQUIRED" or r.get("status") == "SUPERSEDED_BY_COG"]
    tex = [r for r in orows if "terrain texture" in (r.get("used_for") or [])]
    conv = [r for r in orows if (r.get("conversion") or {}).get("code") == "ORTHOPHOTO_CONVERSION_REQUIRED"]
    ok_ortho = [r for r in orows if r.get("role") == "ortho" and r.get("status") == "OK"]
    # v5.2: the overview drape at Generate was stopped (memory headroom) or could not be read - said as such
    ov_stop = [(r, seg) for r in ok_ortho for seg in (r.get("note") or "").split("; ")
               if "not draped on the overview" in seg]
    if tex:
        ortho = {"status": "LOADED", "file": tex[0]["name"], "reason": ""}
    elif ov_stop and any(p.get("overview") for p in res.patches) and not any(not p.get("overview") for p in res.patches):
        r0, seg = ov_stop[0]
        ortho = {"status": seg.split(":", 1)[0], "file": r0["name"],
                 "reason": seg.split(":", 1)[1].strip() + " - the orthophoto is draped when an area is selected"}
    elif ok_ortho and any(p.get("overview") for p in res.patches) and not any(not p.get("overview")
                                                                             for p in res.patches):
        ortho = {"status": "AREA_NOT_SELECTED", "file": ok_ortho[0]["name"],
                 "reason": "the orthophoto is draped on the detailed terrain of a selected area"}
    elif conv:
        # v5.2: the ECW's own decoder status (ECW_DECODER_UNAVAILABLE / ECW_LICENCE_REQUIRED), with the conversion
        c0 = conv[0]
        code = c0.get("status") if c0.get("status") in ECW_BLOCKED else "ORTHOPHOTO_CONVERSION_REQUIRED"
        ortho = {"status": code, "file": c0["name"], "conversion": c0["conversion"]["code"],
                 "reason": c0["conversion"]["format"] + " - convert it once to a Cloud Optimized GeoTIFF in an "
                           "authorised cloud environment (docs/ecw_conversion.md): " + c0["conversion"]["command"]}
    else:
        out = category_outcome(orows, searched=True, search_complete=True)
        ortho = {"status": out, "file": orows[0]["name"] if orows else None,
                 "reason": (orows[0].get("note") or "") if orows else "no RGB orthophoto raster was found"}
    ce = res.collar_elevations
    missing = [c for c in ce if c.get("original_source") != "SURVEY_MEASURED"]
    rec = [c for c in missing if c.get("final_source") == "DEM_DERIVED"]
    why = sorted({c.get("reason") or "" for c in missing if c.get("final_source") != "DEM_DERIVED"} - {""})
    col = {"status": "NOT_NEEDED" if not missing else "RECOVERED" if len(rec) == len(missing) else
           "PARTIAL" if rec else "NOT_RECOVERED", "missing": len(missing), "recovered": len(rec),
           "reason": "; ".join(why[:3])}
    return {"dem": dem, "ortho": ortho, "collar_elevation": col,
            "terrain": {"status": res.status, "reason": res.message}}


def selection_reasons(rasters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """v5.0: why each raster used by the 3D scene was chosen - from its verified metadata, never from its
    name alone (codes + numbers; the page translates them)."""
    out = []
    for r in rasters:
        used = list(r.get("used_for") or [])
        if not used:
            continue
        why: list[dict[str, Any]] = []
        m = r.get("repository_match")
        if m == "name":
            why.append({"code": "PROJECT_NAME_MATCH"})
        elif m in ("similar", "spatial"):
            why.append({"code": "FOOTPRINT_VERIFIED", "n": r.get("collars_valid")})
        else:
            why.append({"code": "PROJECT_FOLDER"})
        if r.get("role"):
            why.append({"code": "CONTENT_" + str(r["role"]).upper(), "text": r.get("content") or ""})
        if r.get("crs"):
            why.append({"code": "CRS", "text": r["crs"], "alignment": r.get("alignment") or ""})
        if r.get("collars_in_bounds"):
            why.append({"code": "COLLARS_INSIDE", "n": r.get("collars_in_bounds"), "valid": r.get("collars_valid")})
        if r.get("res"):
            why.append({"code": "RESOLUTION", "n": r.get("res")})
        if r.get("vertical_datum") or r.get("vertical_status"):
            why.append({"code": "VERTICAL", "text": r.get("vertical_datum") or "",
                        "status": r.get("vertical_status") or ""})
        lay = r.get("layout") or {}
        if lay:
            why.append({"code": "LAYOUT", "text": lay.get("kind") or "", "range_reads": lay.get("range_reads") or "",
                        "cog_required": bool(lay.get("cog_required"))})
        out.append({"name": r.get("name"), "role": r.get("role"), "used_for": used, "source": r.get("source"),
                    "reasons": why})
    return out


def dem_diagnosis(res: TerrainResult, configured: int, searched: bool) -> dict[str, Any]:
    """v4.7: the DEM decision as an ordered checklist - repository configured, accessible, project
    names, name match, raster metadata, collar CRS, coverage, partial (range) reads, used - with the
    first failing check as the reason. Counts, statuses and raster names only."""
    rep = res.repository or {}
    reps = rep.get("repositories") or []
    elev = [r for r in res.rasters if (r.get("role") in ("dem", "dsm") or r.get("name_role") in ("dem", "dsm"))]
    from_repo = [r for r in elev if r.get("repository_match")]
    used = [r for r in elev if "terrain geometry" in (r.get("used_for") or [])]
    checks: list[dict[str, Any]] = []

    def add(key: str, ok: bool | str | None, detail: str) -> None:
        checks.append({"check": key, "status": ok if isinstance(ok, str) else "OK" if ok else "N/A" if ok is None
                       else "FAILED", "detail": detail})
    add("repository_configured", configured > 0,
        f"{configured} repository link(s) set" if configured else "NGM_DEM_REPOSITORY_URLS is not set on the server "
        "(Render → Environment); only the project folder was searched")
    if configured:
        bad = [r for r in reps if r.get("status") != "SEARCHED"]
        add("repository_access", bool(reps) and not bad and searched,
            "not searched in this run (terrain stage not reached)" if not searched else
            "; ".join(f"repository {r.get('index')}: {r.get('status')}" + (f" ({r.get('code')})" if r.get("code") else "")
                      for r in reps) or "no repository listed")
        names = [p.get("name") for p in rep.get("projects") or []]
        add("project_names", bool(names), ", ".join(map(str, names)) or "no project name could be derived from the "
            "linked folder, its parents or the table names - enter the project name in Options")
        matched = [n for r in reps for n in (r.get("matched") or [])]
        cands = [n for r in reps for n in (r.get("spatial_candidates") or [])]
        add("name_match", bool(matched) or (None if cands else False),
            f"matched by name: {', '.join(matched)}" if matched else
            f"no name match; checked by location instead: {', '.join(cands)}" if cands else
            f"no raster name matches the project names ({sum(r.get('rasters') or 0 for r in reps)} raster(s) listed)")
    pool = from_repo or elev
    if pool:
        opened = [r for r in pool if r.get("crs") or r.get("status") == "OK"]
        add("raster_metadata", bool(opened), "; ".join(f"{r['name']}: {r.get('status')}" + (f" ({r.get('crs')})"
                                                                                           if r.get("crs") else "")
                                                        for r in pool[:6]))
        cc = res.collar_crs or {}
        add("collar_crs", bool(cc.get("epsg")), f"{cc.get('status') or 'UNKNOWN'}" + (
            f" EPSG:{cc['epsg']}" if cc.get("epsg") else " - confirm the collar CRS (EPSG) to align the DEM"))
        if cc.get("epsg"):
            add("coverage", any(r.get("collars_in_bounds") for r in pool),
                "; ".join(f"{r['name']}: {r.get('collars_in_bounds', 0)} collar(s) inside, "
                          f"{r.get('collars_valid', 0)} with valid elevation" for r in pool[:6]))
        # v5.1: the content check (sampled values) - a DEM rejected here was reported as "not found" before
        opened_ok = [r for r in pool if r.get("content")]
        if opened_ok:
            bad = [r for r in opened_ok if r.get("status") in REJECTED]
            add("content", len(bad) < len(opened_ok),
                "; ".join(f"{r['name']}: {r.get('note') or r.get('status')}" for r in bad[:3]) if bad else
                "; ".join(f"{r['name']}: {r.get('content')}" for r in opened_ok[:3]))
        lay = [(r["name"], r.get("layout") or {}) for r in pool if r.get("layout")]
        if lay:  # v5.1: a slow layout is a warning (row-sampled reads still work), never the blocking reason
            add("range_reads", "WARNING" if any(lo.get("cog_required") for _, lo in lay) else True,
                "; ".join(f"{n}: {lo.get('kind')}" + (" - COG conversion required (see the raster row)"
                                                      if lo.get("cog_required") else "") for n, lo in lay[:6]))
    elif not configured or searched:
        add("dem_found", False, "no DEM/DTM/DSM raster in the project folder" + (
            " or matching in the central repository" if configured else ""))
    add("used_for_terrain", bool(used), ", ".join(r["name"] for r in used) or "no DEM used")
    first = next((c for c in checks if c["status"] == "FAILED"), None)
    return {"used": [r["name"] for r in used], "checks": checks,
            "reason": None if used else (first["detail"] if first else "see the raster table")}


def _hillshade(z: np.ndarray, cell: float, azimuth: float = 315.0, altitude: float = 45.0) -> np.ndarray:
    zf = np.where(np.isfinite(z), z, np.nanmean(z) if np.isfinite(z).any() else 0.0)
    g_row, g_col = np.gradient(zf, cell, cell)
    dzdx, dzdy = g_col, -g_row  # rows run north -> south
    slope = np.arctan(np.hypot(dzdx, dzdy))
    aspect = np.arctan2(dzdy, -dzdx)
    zen = math.radians(90.0 - altitude)
    az = math.radians((360.0 - azimuth + 90.0) % 360.0)
    hs = math.cos(zen) * np.cos(slope) + math.sin(zen) * np.sin(slope) * np.cos(az - aspect)
    out = np.clip(hs, 0, 1) * 255.0
    out[~np.isfinite(z)] = 0
    return out.round()


# v4.5 terrain memory budget. Terrain grids are allocated after the drillhole model exists, so the
# process already holds the session's tables: before any DEM / orthophoto window is decoded the
# process memory (RSS) is measured and the grid resolution is chosen to fit the headroom under the
# instance limit (GDAL block cache and a serialisation reserve counted). Too little headroom: no
# terrain grid is read and the exact numbers are reported (RESOURCE_LIMIT) - never an out-of-memory
# kill that would also lose the drillhole model. A smaller grid is a coarser terrain, never a fake one.
GRID_BYTES_PER_CELL = 160  # z + RGB float32 grids, reprojection sources, mask, float64 hillshade, JSON lists
MIN_GRID = 64
TEXTURE_BYTES_PER_CELL = 48  # v5.2 overview drape: RGB float32 window + reprojected grid + mask


def memory_mb() -> tuple[float | None, float | None]:
    """(memory in use, same) - v4.8: the container's (ngm3d/memory.py), not only this process's RSS."""
    from ..memory import used_mb

    u = used_mb()
    return u, u


def memory_limit_mb(cfg: dict[str, Any] | None = None) -> float | None:
    """The memory the terrain stage may grow to (None: not enforced): v4.8 the memory budget's hard
    limit (config `memory.hard_mb`) unless `terrain.memory_limit_mb` or the env variable sets one."""
    cfg = cfg if cfg is not None else tcfg()
    v: Any = cfg.get("memory_limit_mb")
    if v is None:
        from ..memory import budget

        v = budget().hard_mb
    env = os.environ.get("NGM_TERRAIN_MEMORY_LIMIT_MB", "").strip()  # host tuning; "0" = off
    if env:
        try:
            v = float(env)
        except ValueError:
            pass
    return float(v) if v else None


def memory_plan(cfg: dict[str, Any], n_patches: int, rss_mb: float | None = None) -> dict[str, Any]:
    """Grid side (vertices) for `n_patches` terrain patches within the memory headroom."""
    gmax = int(cfg.get("grid_max_cells", 320))
    gmax = max(MIN_GRID, min(gmax, int(math.sqrt(400_000 / max(1, n_patches)))))
    limit = memory_limit_mb(cfg)
    cache = float(cfg.get("gdal_cache_mb", 64))
    reserve = float(cfg.get("memory_reserve_mb", 24))
    plan: dict[str, Any] = {"limit_mb": limit, "rss_mb": rss_mb, "gdal_cache_mb": cache, "reserve_mb": reserve,
                            "patches": n_patches, "grid_requested": gmax, "grid": gmax, "headroom_mb": None,
                            "status": "NOT_MEASURED" if limit is None or rss_mb is None else "OK"}
    if plan["status"] == "NOT_MEASURED":
        return plan
    headroom = limit - rss_mb - cache - reserve
    plan["headroom_mb"] = round(headroom, 1)
    per_cell = GRID_BYTES_PER_CELL * max(1, n_patches)
    if headroom * 1048576 < per_cell * MIN_GRID * MIN_GRID or headroom < float(cfg.get("memory_min_headroom_mb", 16)):
        plan.update(status="RESOURCE_LIMIT", grid=0)
        return plan
    fit = int(math.sqrt(headroom * 1048576 / per_cell))
    if fit < gmax:
        plan.update(status="REDUCED", grid=max(MIN_GRID, fit))
    return plan


def memory_text(plan: dict[str, Any]) -> str:
    return (f"server memory {plan['rss_mb']} MB in use, terrain limit {plan['limit_mb']:.0f} MB (GDAL cache "
            f"{plan['gdal_cache_mb']:.0f} MB and {plan['reserve_mb']:.0f} MB reserve counted): headroom "
            f"{plan['headroom_mb']} MB")


# v4.5: one outcome per terrain raster and per terrain category (DEM / orthophoto), so the report never
# says "not found" when raster support was unavailable or the search did not finish
OUTCOMES = ("NOT_SEARCHED", "SEARCH_INCOMPLETE", "NOT_FOUND", "FOUND", "UNSUPPORTED", "INCOMPATIBLE_CRS",
            "OUTSIDE_COVERAGE", "RESOURCE_LIMIT", "UNREADABLE", "LOADED", "AMBIGUOUS", "REJECTED")
ECW_BLOCKED = ("ECW_DECODER_UNAVAILABLE", "ECW_LICENCE_REQUIRED")
_NOT_INSPECTED = ("RUNTIME_UNSUPPORTED", "NOT_INSPECTED_LIMIT", "DRIVER_UNAVAILABLE", "TIME_LIMIT",
                  "READ_BUDGET_EXCEEDED", "WINDOW_TOO_LARGE", "UNREADABLE", "ACCESS_ERROR", "SUPERSEDED_BY_COG") \
    + ECW_BLOCKED


def raster_role(row: dict[str, Any]) -> str:
    """Role by content when the raster was inspected, by its name when it could not be opened."""
    if row.get("role"):
        return row["role"]
    named = row.get("user_role") or row.get("name_role") or ""
    if row.get("status") in _NOT_INSPECTED:
        return named
    # v5.1: a raster named (or set) as DEM / DSM / orthophoto that failed a check stays in its category as
    # REJECTED with the reason - never "not found"
    return named if named in ("dem", "dsm", "ortho") and row.get("status") in REJECTED + ("NOT_GEOREFERENCED",) else ""


def raster_outcome(row: dict[str, Any]) -> str:
    st, al = row.get("status") or "", row.get("alignment") or ""
    if "MEMORY_LIMIT" in (row.get("note") or "") and not any(u.startswith("terrain") for u in row.get("used_for") or []):
        return "RESOURCE_LIMIT"  # sampled for collar elevations at most; no terrain grid was read
    if row.get("used_for"):
        return "LOADED"
    if st in ("RUNTIME_UNSUPPORTED", "DRIVER_UNAVAILABLE") + ECW_BLOCKED:
        return "UNSUPPORTED"
    if st == "SUPERSEDED_BY_COG":
        return "FOUND"
    if st == "AMBIGUOUS_PROJECT_MATCH":
        return "AMBIGUOUS"
    if st in ("TIME_LIMIT", "READ_BUDGET_EXCEEDED", "WINDOW_TOO_LARGE", "NOT_INSPECTED_LIMIT") \
            or any(c in (row.get("note") or "") for c in ("WINDOW_TOO_LARGE", "MEMORY_LIMIT")):
        return "RESOURCE_LIMIT"
    if st in ("UNREADABLE", "ACCESS_ERROR"):
        return "UNREADABLE"
    if st == "NOT_GEOREFERENCED" or al in ("RASTER_CRS_MISSING", "COLLAR_CRS_UNKNOWN", "TRANSFORM_FAILED"):
        return "INCOMPATIBLE_CRS"
    if al == "NO_OVERLAP":
        return "OUTSIDE_COVERAGE"
    if st in REJECTED:
        return "REJECTED"
    return "FOUND"


_OUTCOME_ORDER = ("LOADED", "AMBIGUOUS", "FOUND", "RESOURCE_LIMIT", "INCOMPATIBLE_CRS", "REJECTED", "OUTSIDE_COVERAGE",
                  "UNSUPPORTED", "UNREADABLE")


def category_outcome(rows: list[dict[str, Any]], *, searched: bool, search_complete: bool) -> str:
    """Outcome of one terrain category (rows = its rasters)."""
    if not searched:
        return "NOT_SEARCHED"
    outs = {raster_outcome(r) for r in rows}
    for o in _OUTCOME_ORDER:
        if o in outs:
            return o
    return "NOT_FOUND" if search_complete else "SEARCH_INCOMPLETE"


def _found_not_read(files: list[SourceFile], roles: dict[str, str], why: str) -> TerrainResult:
    """Raster support is unavailable in this process: list the candidate rasters (by name only, never
    opened) as FOUND - not 'not found' - and say exactly why none was read."""
    res = TerrainResult(status="UNSUPPORTED_RUNTIME", message=why)
    for f in files:
        if is_raster(f):
            nrole, basis = name_role(f)
            derived = nrole == "derived" and roles.get(f.file_id) not in ("dem", "dsm", "ortho")
            res.rasters.append({"file_id": f.file_id, "name": f.name, "path": f.path,
                                "size_mb": round((f.size or 0) / 1048576, 1), "name_role": nrole or "",
                                "name_basis": basis, "user_role": roles.get(f.file_id, ""),
                                "status": "DERIVED_PRODUCT" if derived else "RUNTIME_UNSUPPORTED", "role": "",
                                "content": "", "alignment": "", "used_for": [], "sidecars": [],
                                "note": "thematic or derived product by its name - not terrain" if derived else why})
        elif is_vector(f) or is_pointcloud(f):
            res.other_files.append({"file_id": f.file_id, "name": f.name, "path": f.path,
                                    "kind": "point_cloud" if is_pointcloud(f) else "vector",
                                    "size_mb": round((f.size or 0) / 1048576, 1), "status": "LISTED_NOT_USED",
                                    "note": ""})
    return res


def build_terrain(connector, files: list[SourceFile], collars: pd.DataFrame, crs: dict[str, Any],
                  roles: dict[str, str] | None = None, progress: Callable[[str], None] | None = None,
                  cancelled: Callable[[], bool] | None = None, area_holes: set[str] | None = None,
                  phase: Callable[[str], None] | None = None,
                  deadline: Callable[[str], float] | None = None,
                  repository: dict[str, dict[str, Any]] | None = None,
                  dem_choice: str | None = None) -> TerrainResult:
    """Never raises for data problems (outcome in TerrainResult.status); re-raises a cancellation
    as ReadLimit('CANCELLED').

    Every raster's metadata is inspected (header + a small sample) and the DEM is sampled at every
    collar it covers (DEM-derived elevations for the whole project), but DEM and orthophoto windows
    are read only for the collar group(s) of `area_holes` (default: the largest group) - other
    areas are loaded on request. `phase(name)` is called at terrain_inspect / terrain_elevations /
    terrain_dem / terrain_ortho; `deadline(name)` gives each phase its own time limit (monotonic)."""
    if not tcfg().get("enabled", True):
        return TerrainResult(status="DISABLED", message="Terrain is disabled in the configuration.")
    from .capability import log_line, probe, unavailable_message

    cap = probe()
    if not cap["terrain_enabled"]:
        log.error("terrain capability %s", log_line(cap))  # exception class + library names, no data
        return _found_not_read(files, roles or {}, unavailable_message(cap))
    b = _Builder(connector, files, collars, crs, roles or {}, progress, cancelled, area_holes, phase, deadline,
                 repository, dem_choice)
    try:
        with gdal_env():
            return b.build()
    except ReadLimit as exc:
        b.rio.close()
        if exc.code == "CANCELLED":
            raise
        b.res.status, b.res.message = "FAILED", f"Terrain stopped: {exc.code}"
        return b.res
    except Exception as exc:  # terrain must never break the drillhole model
        b.rio.close()
        if exc.__class__.__name__ == "ProcessingError":  # cancellation from the engine's progress step
            raise
        log.error("Terrain failed: %s", type(exc).__name__)  # no names or values in logs
        b.res.status, b.res.message = "FAILED", f"Terrain could not be built ({type(exc).__name__})."
        return b.res
