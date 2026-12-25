"""Live processing engine: one Google Drive link in, one in-memory 3D model out.

    v5.2 dependency order (coordinator.STAGES8, shown stage by stage on the page):
    1 project discovery (drillhole + terrain folders, DEM repositories) -> 2 collar / survey tables and the
    collar CRS -> 3 DEM (content check, collar elevations, overview terrain) -> 4 orthophoto (texture on the
    terrain) -> 5 drillhole geometry (trajectories with the recovered collar elevations) -> 6 pXRF tables
    (parse, normalise, QA/QC, positions along the trajectories) -> 7 unified 3D model (built once) ->
    8 final validation (run status). With no confirmed collar CRS the DEM and orthophoto wait: the drillhole
    model is published first and the terrain follows (the v4.x progressive order).

Every stage has its own time budget (config `stages`, StageClock) inside the job limit: a stage
that reaches it stops safely, keeps what it produced and is reported as incomplete
(PARTIAL_SUCCESS) - the drillhole model is never lost to a slow terrain or listing stage, and
terrain can be retried for the same or another area without re-reading the drillhole files
(`terrain_update`, from a packed context held in the session's memory only). Per-stage
performance (time, Drive requests, folders, files, downloads, bytes, retry and throttle waits,
memory) is reported and logged as counts only.

Nothing is written to disk. Source files are downloaded into memory, parsed and released;
the result (ModelResult) lives only in the caller's memory - the user's dashboard session -
until it is replaced, cleared or the session expires. There is no archive, registry,
version history or database. The same engine and the same visualization template are used
for every dataset: nothing here is specific to one project.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import gc
import hashlib
import json
import logging
import re
import secrets
import time
import traceback
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import TEMPLATE_ID, config
from .connectors.base import SourceAccessError, SourceConnector
from .connectors.drive_errors import RESOLUTION, drive_link
from .connectors.urls import InvalidSourceURL, parse_drive_url
from .coordinator import STEP_STAGE, RunStages, outcome_state
from .discovery import DiscoveryResult, discover, file_matches
from .discovery.scope import TIER_PRIORITY, relevant_file
from .discovery.tables import timed
from .discovery.targeted import Plan, TargetedScope, TerrainScope, is_terrain_file
from .discovery.targeted import locate as locate_drilling
from .geo.wgs84 import decimate
from .models import Issue, SourceFile
from .normalization import (Overrides, detect_crs, normalize_collars, normalize_intervals, normalize_pxrf_tables,
                            normalize_surveys, unit_hints)
from .normalization.areas import areas_from_paths, assign_areas, clean_folder_name
from .normalization.overrides import TABLE_KINDS
from .normalization.pxrf import concat_compact
from .parsers.sample_id import _GENERIC_HOLE_RE, SampleIdParser, canon_hole_id
from .terrain import TerrainResult, build_terrain
from .terrain.build import (CONFIRMED_CRS, category_outcome, dem_diagnosis, early_crs_candidates, early_footprints, raster_outcome,
                            raster_role)
from .terrain.classify import OVERRIDE_ROLES, descend_folder, is_derived, is_raster, keep_file, name_role
from .terrain.drive_io import ReadLimit
from .terrain.repository import project_names, repository_urls, scan_repositories
from .trajectory import build_trajectories, detect_dip_convention, locate, trace_polylines
from .discovery.classify import KW as _CLASSIFY_KW
from .discovery.provenance import DATASETS, is_integrated, select_sources

PXRF_KW = _CLASSIFY_KW["pxrf"]
from .memory import MemoryBudgetExceeded, admit, job_need_mb, require
from .memory import current as memory_now
from .memory import describe as memory_refusal
from .util import fingerprint, memory_mb, release_memory, scrub_secrets, utcnow
from .validation.audit import audit_summary, hole_audit, holes_in_paths
from .validation.completeness import completeness
from .validation.qaqc import apply_qaqc
from .validation.report import refresh_terrain as refresh_terrain_report
from .validation.report import render_report
from .geophysics.ip_grid import is_grid_file
from .normalization.lithology import lithology_status, select_lithology
from .visualization.model import audit_records, build_payload, encode_payload
from .visualization.model import model_config as build_model_config
from .visualization.stats import element_statistics

log = logging.getLogger(__name__)

# Progressive order: the drillhole + pXRF model is built (and, with `on_model`, handed out) before
# terrain; terrain then updates the model. A terrain failure never removes the drillhole model.
STAGES = ("validate_url", "verify_access", "discover_drillholes", "terrain_search", "read_collars",
          "normalise_collars", "terrain_inspect", "terrain_elevations", "terrain_dem", "terrain_ortho",
          "build_geometry", "read_tables", "normalise", "qaqc_xyz", "build_model", "terrain_model", "validate_run")
# Performance report: the processing stages A-G and the engine steps each one covers (the user-visible
# eight-stage progress is coordinator.STAGES8)
STAGE_GROUPS = (("A", "drillhole_discovery", ("validate_url", "verify_access", "discover_drillholes")),
                ("B", "collar_pxrf", ("read_collars", "normalise_collars", "build_geometry", "read_tables", "normalise",
                                      "qaqc_xyz")),
                ("C", "model_publication", ("build_model", "validate_run")),
                ("D", "terrain_discovery", ("terrain_search", "terrain_inspect")),
                ("E", "dem", ("terrain_dem",)),
                ("F", "orthophoto", ("terrain_ortho",)),
                ("G", "collar_elevations", ("terrain_elevations", "terrain_model")))
STAGE_STATUSES = ("DONE", "PARTIAL_TIME_BUDGET", "SKIPPED_TIME_BUDGET", "NOT_NEEDED", "FAILED", "CANCELLED",
                  "NOT_STARTED", "UNSUPPORTED_RUNTIME", "RESOURCE_LIMIT", "BLOCKED", "SKIPPED")
ProgressFn = Callable[[str, "str | None"], None]
STATUSES = ("MODEL_READY", "NEEDS_MAPPING", "NO_MODEL", "FAILED")

PXRF_LONG_ORDER = ["Area", "Hole_ID", "Sample_ID", "Measurement_ID", "Depth_m", "Easting", "Northing", "Elevation",
                   "Instrument", "Instrument_Serial", "Measurement_Method", "Beam_Status", "Element", "Original_Value",
                   "Original_Unit", "Normalized_Value_ppm", "Measurement_Error", "Detection_Limit", "LOD_Flag",
                   "QC_Flag", "Repeat_Flag", "Source_File_ID", "Source_File_Name", "Source_Sheet", "Source_Row",
                   "Trajectory_Method", "Validation_Status"]
_READING_COLS = ["Reading_UID", "Hole_ID", "Sample_ID", "Measurement_ID", "Depth_m", "Easting", "Northing",
                 "Elevation", "Area", "Instrument", "Instrument_Serial", "Measurement_Method", "Beam_Status",
                 "QC_Flag", "Repeat_Flag", "Source_File_ID", "Source_File_Name", "Source_Sheet", "Source_Row",
                 "Trajectory_Method", "Validation_Status", "Exclusion_Reason", "Coordinate_Mode", "Depth_From",
                 "Depth_To", "Depth_Source", "Measurement_Time", "Hole_Status", "Hole_Candidate"]
COUNT_KEYS = ("source_files", "holes_collar", "holes_with_pxrf", "holes_in_3d", "holes_discovered",
              "holes_absolute_3d", "holes_relative_only", "holes_excluded", "holes_filtered_out",
              "holes_by_exclusion_reason", "readings_total", "readings_valid",
              "readings_relative_only", "readings_qc", "readings_excluded", "export_duplicates_removed",
              "repeat_readings", "pxrf_values", "values_valid", "values_below_lod", "values_unit_unknown",
              "survey_holes")


class ProcessingError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ProcessRequest:
    source_url: str
    holes: list[str] | None = None  # optional subset: exact IDs or globs ("ABDH*")
    project_name: str | None = None  # display label only
    mapping: dict[str, Any] | None = None  # session-scoped user confirmations (Overrides schema)
    # datasets read for the model (discovery.provenance): default actual field data of the latest
    # field year; optional actual_earlier, historical, derived, planned, equivalent_exports
    datasets: list[str] | None = None


# ----------------------------------------------------------------------------- derived tables
def _long_table(t: dict[str, pd.DataFrame]) -> pd.DataFrame:
    readings, values = t["pxrf_3d_coordinates"], t["pxrf_values"]
    cols = [c for c in _READING_COLS if c in readings.columns]
    long = values.merge(readings[cols].rename(columns={"Validation_Status": "Reading_Status"}), on="Reading_UID",
                        how="left")
    return long[[c for c in PXRF_LONG_ORDER if c in long.columns] + [c for c in long.columns
                                                                    if c not in PXRF_LONG_ORDER]]


def _excluded_table(t: dict[str, pd.DataFrame]) -> pd.DataFrame:
    long = _long_table(t)
    return long[long["Reading_Status"].isin(["EXCLUDED"]) | long["Validation_Status"].isin(
        ["UNIT_UNKNOWN", "NEGATIVE_VALUE", "NON_NUMERIC", "ABOVE_RANGE"])].reset_index(drop=True)


def _qaqc_table(t: dict[str, pd.DataFrame]) -> pd.DataFrame:
    r = t["pxrf_3d_coordinates"]
    return r[(r["QC_Flag"] != "") | (r["Exclusion_Reason"] != "") | (r["Repeat_Flag"] != "")].reset_index(drop=True)


_DERIVED: dict[str, Callable[[dict[str, pd.DataFrame]], pd.DataFrame]] = {
    "pxrf": _long_table, "pxrf_excluded": _excluded_table, "qaqc": _qaqc_table}


@dataclass
class ModelResult:
    """Everything one processing run produced - held in memory only."""

    status: str  # MODEL_READY | NEEDS_MAPPING | NO_MODEL | FAILED
    message: str = ""
    error_code: str | None = None
    source: dict[str, Any] = field(default_factory=dict)
    project_name: str | None = None
    processed_at: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    qaqc_report: dict[str, Any] = field(default_factory=dict)
    manifest: dict[str, Any] = field(default_factory=dict)
    schema: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] | None = None
    payload_gz: bytes | None = None
    model_config: dict[str, Any] | None = None
    report_md: str = ""
    audit: list[dict[str, Any]] = field(default_factory=list)  # drillhole inclusion audit (kept after release)
    geo_context: dict[str, Any] = field(default_factory=dict)  # collar CRS + positions
    terrain_report: dict[str, Any] = field(default_factory=dict)  # terrain source report (no grids)
    terrain_gz: bytes | None = None  # terrain patches for the viewer (gzip JSON), kept after release
    discovery: dict[str, Any] = field(default_factory=dict)  # listing statistics and discovery checklist
    timings: dict[str, float] = field(default_factory=dict)
    base_tables: dict[str, pd.DataFrame] = field(default_factory=dict, repr=False)
    # run record / failure report: diagnostic ID, stage, exception type, code location, memory, timing
    diagnostic: dict[str, Any] = field(default_factory=dict)
    phase: str = "complete"  # "drillholes": handed out before terrain (progressive); "complete": final
    run_stages: dict[str, Any] = field(default_factory=dict)  # v5.2: the eight stages' states (coordinator)
    # packed context for terrain retry / another area (session memory only; never sent or logged)
    retained: dict[str, Any] | None = field(default=None, repr=False)
    # v5.4: where IP grids may be (folder IDs / files; session memory only, never sent or logged)
    ip_seed: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def ok(self) -> bool:
        return self.status == "MODEL_READY"

    def table(self, name: str) -> pd.DataFrame:
        """Standard tables: collar, survey, pxrf (long), pxrf_3d_coordinates, pxrf_values,
        pxrf_duplicates, pxrf_excluded, qaqc, traces, pxrf_statistics, completeness,
        geology, geotech, assay_readings, assay_values."""
        if name in self.base_tables:
            return self.base_tables[name]
        if name in _DERIVED and self.base_tables:
            return _DERIVED[name](self.base_tables)
        raise KeyError(name)

    def counts(self) -> dict[str, Any]:
        """Counts only - no measurement values, coordinates, hole IDs or names (safe for CI logs)."""
        s = self.summary
        out: dict[str, Any] = {"status": self.status, "error_code": self.error_code}
        out.update({k: s.get(k) for k in COUNT_KEYS if k in s})
        if s:
            out["tables_by_kind"] = s.get("tables_by_kind")
            out["elements"] = s.get("elements")
            out["areas"] = len(s.get("areas") or [])
            out["schema_confirmations_pending"] = sum(1 for i in self.schema.get("items", []) if i.get("blocking"))
        return out

    def release_tables(self) -> None:
        """Drop the DataFrames once the browser-facing artifacts exist (saves session memory)."""
        self.base_tables = {}
        self.payload = None


# ----------------------------------------------------------------------------- helpers
def _hole_filter(holes: list[str] | None):
    if not holes:
        return None
    pats = [canon_hole_id(h) if "*" not in h and "?" not in h else h.upper() for h in holes]

    def ok(hid: str | None) -> bool:
        return bool(hid) and any(fnmatch.fnmatchcase(hid, p) for p in pats if p)
    return ok


def _meaningful_name(name: str) -> str | None:
    generic = {g.lower() for g in config.system()["project_name_detection"]["generic_folder_names"]}
    cleaned = clean_folder_name(name or "")
    stripped = re.sub(r"\b(19[89]\d|20\d\d)\b", "", cleaned).strip(" _-.")
    if not stripped or stripped.lower() in generic or re.fullmatch(r"[\d\W_]+", stripped):
        return None
    return cleaned


class _Progress:
    """Forwards stage changes to the caller and records per-stage timings."""

    def __init__(self, fn: ProgressFn | None, timings: dict[str, float],
                 cancelled: Callable[[], bool] | None = None, meter: Callable[[], dict] | None = None,
                 stages: RunStages | None = None):
        self.fn, self.timings = fn, timings
        self.stages = stages if stages is not None else RunStages()
        self.last_ok: str | None = None  # last stage that completed (diagnostics)
        self.failed_stage: str | None = None
        self.cancelled = cancelled or (lambda: False)
        self.stage: str | None = None
        self.t0 = time.perf_counter()
        self.meter = meter or (lambda: {})
        self.m0: dict = {}
        self.metrics: dict[str, dict[str, float]] = {}  # per step: Drive request counters and waits

    def __call__(self, stage: str, detail: str | None = None) -> None:
        if self.cancelled():
            raise ProcessingError("CANCELLED", "Processing was cancelled. Nothing was stored; the previous model "
                                               "(if any) is unchanged.")
        if stage != self.stage:
            if self.stage:
                self.last_ok = self.stage
            self.close()
            self.stage, self.t0 = stage, time.perf_counter()
            self.m0 = self._snap()
        try:
            self.stages.step(stage, detail)
        except Exception:  # the stage display never breaks processing
            pass
        if self.fn:
            try:
                self.fn(stage, detail)
            except Exception:  # a progress display must never break processing
                pass

    def mark(self, key: str, state: str, reason: str = "", **info: Any) -> None:
        """v5.2: a stage's outcome (coordinator states) - shown on the page as it happens."""
        try:
            self.stages.done(key, state, reason, **info)
        except Exception:  # noqa: BLE001 - the stage display never breaks processing
            log.warning("stage mark failed key=%s state=%s", key, state)

    def _snap(self) -> dict:
        try:
            return dict(self.meter() or {})
        except Exception:  # metrics never break processing
            return {}

    def close(self) -> None:
        if self.stage:
            self.timings[self.stage] = round(self.timings.get(self.stage, 0.0) + time.perf_counter() - self.t0, 3)
            now = self._snap()
            acc = self.metrics.setdefault(self.stage, {})
            for k, v in now.items():
                if isinstance(v, (int, float)):
                    acc[k] = acc.get(k, 0) + v - (self.m0.get(k) or 0)
            self.stage = None


_FIRST_TOKENS = ("collar", "collars", "survey", "surveys", "коллар")


def _first_named(sf: SourceFile) -> bool:
    name = (sf.name or "").lower()
    return any(t in name for t in _FIRST_TOKENS)


def _with_crs(req: "ProcessRequest", crs: dict[str, Any]) -> "ProcessRequest":
    """The request with a user-confirmed collar CRS in its session mapping (never written to Drive)."""
    mapping = dict(req.mapping or {})
    mapping["crs"] = {"epsg": int(crs["epsg"]), "text": f"EPSG:{int(crs['epsg'])}",
                      "confirmed_by": crs.get("confirmed_by")}
    return dataclasses.replace(req, mapping=mapping)


def raster_terrain_disabled() -> TerrainResult:
    """Project rasters switched off by the deployment (env NGM_RASTER_TERRAIN=0; v5.0 default: on)."""
    return TerrainResult(status="DISABLED", message="Project DEM / orthophoto files are not read: raster terrain is "
                                                    "switched off in this deployment (NGM_RASTER_TERRAIN=0).")


def _late_crs(tables: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any] | None:
    """A collar CRS the user confirmed while this run was going (session only) that differs from the one the
    tables have; None otherwise. Nothing is applied here."""
    prov = ctx.get("crs_provider")
    if prov is None:
        return None
    try:
        confirmed = prov()
    except Exception:  # noqa: BLE001 - a session callback never breaks processing
        return None
    if not confirmed or not confirmed.get("epsg"):
        return None
    cur = tables.get("crs") or {}
    if cur.get("status") == "CONFIRMED_BY_USER" and cur.get("epsg") == int(confirmed["epsg"]):
        return None
    if cur.get("epsg") and cur.get("status") == "STATED_IN_SOURCE" and cur.get("epsg") == int(confirmed["epsg"]):
        return None
    return confirmed


def _apply_late_crs(tables: dict[str, Any], ctx: dict[str, Any]) -> bool:
    """A collar CRS the user confirmed while this import ran (session only) - applied to the model's tables
    unless the same EPSG is already applied. Returns True when the CRS changed."""
    confirmed = _late_crs(tables, ctx)
    if confirmed is None:
        return False
    ctx["req"] = _with_crs(ctx["req"], confirmed)
    ctx["ov"] = Overrides.from_dict(ctx["req"].mapping)
    tables["crs"] = detect_crs([], ctx["req"].mapping["crs"])
    return True


def _crs_evidence(disc: DiscoveryResult) -> list[str]:
    """What the collar and survey tables state about their coordinate system: preamble, headers,
    file / folder names, notes or metadata sheets, and values of CRS-like columns."""
    from .normalization.crs import _TEXT as crs_word

    texts: list[str] = []
    files: set[str] = set()
    for t in disc.by_kind("collar") + disc.by_kind("survey"):
        texts += t.preamble + [t.source.name, t.sheet or "", t.source.path]
        cols = [str(c) for c in t.frame.columns if c != "__row__"][:80]
        texts += cols
        for c in cols:
            if crs_word.search(c) or c.strip().lower() in ("crs", "datum", "projection", "zone"):
                texts += [str(v) for v in t.frame[c].dropna().astype(str).unique()[:20]]
        files.add(t.source.file_id)
    for r in disc.file_reports:
        if r.get("file_id") in files:
            texts += list(r.get("crs_text") or [])
    return texts


def _early_info(disc: DiscoveryResult, ov: Overrides, ctx: dict[str, Any], connector=None) -> dict[str, Any]:
    """v4.7 precheck shown while pXRF is still read: collar CRS evidence and repository DEM candidates.
    v5.0: when the collar CRS is not stated, the DEM headers (CRS + bounds only) say inside which DEM the
    collars fall - offered with the one CRS question at the start, never applied without the user."""
    crs = detect_crs(_crs_evidence(disc), ov.crs)
    rep = ctx.get("repository_report") or {}
    info = ctx.get("repository") or {}
    names = {f.file_id: f.name for f in ctx.get("terrain_files") or []}
    cands = [{"name": names.get(fid, ""), "match": v.get("match"), "group": v.get("group")}
             for fid, v in info.items() if fid in names]
    footprints: list[dict[str, Any]] = []
    if connector is not None and not crs.get("epsg") and config.raster_terrain():
        try:
            footprints = _early_footprints(connector, disc, ov, ctx)
        except Exception as exc:  # noqa: BLE001 - evidence only: the terrain stage checks again
            log.info("early footprints skipped exception=%s", type(exc).__name__)
    return {"collar_tables": len(disc.by_kind("collar")), "crs": {k: crs.get(k) for k in ("status", "epsg", "text")},
            "crs_evidence": [str(x)[:120] for x in (crs.get("evidence") or [])[:4]],
            "needs_crs_confirmation": not crs.get("epsg"),
            "dem_footprints": footprints,
            "crs_candidates": early_crs_candidates(footprints, crs.get("text")),
            "repository": {"configured": len(repository_urls()) if config.raster_terrain() else 0,
                           "searched": bool(ctx.get("repository_scanned")),
                           "statuses": [r.get("status") for r in rep.get("repositories") or []],
                           "projects": [p.get("name") for p in rep.get("projects") or []]},
            "dem_candidates": cands[:12]}


def _early_footprints(connector, disc: DiscoveryResult, ov: Overrides, ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Header checks of up to three DEM candidates: repository name matches first, then DEM / DSM rasters of
    the project folder, then an orthophoto (its georeferencing is evidence too)."""
    collars, _ = normalize_collars(disc.by_kind("collar"), ov)
    if not len(collars):
        return []
    pts = [(float(x), float(y)) for x, y in zip(collars["Easting"], collars["Northing"]) if pd.notna(x) and pd.notna(y)]
    if not pts:
        return []
    files = list(ctx.get("terrain_files") or [])
    info = ctx.get("repository") or {}

    def rank(f: SourceFile) -> int | None:
        if not is_raster(f) or is_derived(f):
            return None
        if (info.get(f.file_id) or {}).get("match"):
            return 0
        role = name_role(f)[0]
        return {"dem": 1, "dsm": 1, "ortho": 2}.get(role or "")
    ranked = sorted((r, i, f) for i, f in enumerate(files) if (r := rank(f)) is not None)
    tc = config.system().get("terrain", {})
    return early_footprints(connector, files, [f for _, _, f in ranked], pts,
                            max_rasters=int(tc.get("early_header_rasters", 3)),
                            max_mb=float(tc.get("early_header_mb", 16)),
                            max_seconds=float(tc.get("early_header_seconds", 20)))


def _collars_first(files: list[SourceFile]) -> list[SourceFile]:
    """Collar and survey tables are read before pXRF tables (stable order otherwise): when the
    read stage reaches its time budget, the holes can still be positioned."""
    def first(sf: SourceFile) -> int:
        name = (sf.name or "").lower()
        return 0 if any(t in name for t in _FIRST_TOKENS) else 1
    return sorted(files, key=first)


def _collar_named(sf: SourceFile) -> bool:
    name = (sf.name or "").lower()
    return any(t in name for t in ("collar", "коллар"))


_NOT_READ_BY_SELECTION = ("NOT_SELECTED_DATASET", "REVIEW_FLAGGED", "EQUIVALENT_EXPORT", "COVERED_BY_INTEGRATED")


def _report_selection(disc: DiscoveryResult, sel, read_anyway: set[str]) -> None:
    """Every listed table file appears in the file report with its dataset - the files of other
    datasets as not selected (never silently dropped), files marked for deletion as flagged."""
    for r in disc.file_reports:
        r.setdefault("dataset", sel.classes.get(r["file_id"], ""))
        if r["file_id"] in read_anyway:
            r["reason"] = "planned collar table: hole IDs only (never measured drilling)"
    for e in sel.excluded:
        f = e["file"]
        if f.file_id in read_anyway:
            continue
        disc.file_reports.append({"file_id": f.file_id, "path": f.full_path, "mime_type": f.mime_type,
                                  "status": e["status"], "dataset": e["dataset"], "reason": e["reason"],
                                  "tables": []})


def _merge_disc(parts: list[DiscoveryResult]) -> DiscoveryResult:
    out = DiscoveryResult()
    for d in parts:
        out.tables += d.tables
        out.file_reports += d.file_reports
        out.content_sha256.update(d.content_sha256)
        out.access_issues += d.access_issues
        out.not_read += d.not_read
    return out


def _reading_sets(t: dict[str, Any]) -> dict[str, dict[float, list[dict[str, float]]]]:
    """hole -> depth -> [element -> value] of the normalised, non-QC readings in `t`."""
    r, v = t["readings"], t["values"]
    if not len(r) or not len(v):
        return {}
    r = r[r["Hole_ID"].notna() & r["Depth_m"].notna() & (r["QC_Flag"].fillna("") == "")] \
        if "QC_Flag" in r.columns else r[r["Hole_ID"].notna() & r["Depth_m"].notna()]
    val = v["Normalized_Value_ppm"].where(v["Normalized_Value_ppm"].notna(),
                                          pd.to_numeric(v["Original_Value"], errors="coerce"))
    vv = v.assign(_v=val)[["Reading_UID", "Element", "_v"]].dropna()
    by_uid: dict[str, dict[str, float]] = {}
    for uid, el, x in vv.itertuples(index=False):
        by_uid.setdefault(uid, {})[el] = float(x)
    out: dict[str, dict[float, list[dict[str, float]]]] = {}
    for uid, h, d in r[["Reading_UID", "Hole_ID", "Depth_m"]].itertuples(index=False):
        out.setdefault(h, {}).setdefault(round(float(d), 2), []).append(by_uid.get(uid, {}))
    return out


def _contained(raw: dict, integ: dict, rel_tol: float = 0.01) -> tuple[bool, int, int]:
    """Is every raw reading in the integrated table (same hole, depth and element values)?"""
    n = ok = 0
    for h, depths in raw.items():
        for d, readings in depths.items():
            cands = integ.get(h, {}).get(d, [])
            for vals in readings:
                n += 1
                for c in cands:
                    common = set(vals) & set(c)
                    if set(vals) <= set(c) and common and all(
                            abs(vals[e] - c[e]) <= rel_tol * max(abs(vals[e]), abs(c[e]), 1e-9) for e in common):
                        ok += 1
                        break
    return n > 0 and ok == n, ok, n


def _read_with_integrated(read: Callable[[list[SourceFile]], DiscoveryResult], to_read: list[SourceFile],
                          files: list[SourceFile], ov: Overrides, connector,
                          datasets: list[str] | None,
                          pre: DiscoveryResult | None = None) -> tuple[DiscoveryResult, dict | None]:
    """Stage B reading with integrated pXRF tables (v4.5). An integrated / consolidated table is read
    first (with the collar and survey tables). It replaces the original per-hole files only when it
    is VALIDATED: a sample of those files (one per hole, up to `sample_files`) is read and every one
    of its readings - hole, depth and element values - must be in the integrated table. Then the
    other original files of the holes it covers are listed as COVERED_BY_INTEGRATED, not read. If any
    sampled reading is missing, every file is read (equivalent readings are removed once, repeats are
    kept). Holes the integrated table does not cover are always read from their own files.
    `pre`: collar / survey tables already read (v4.7 precheck) - used for the hole IDs, not re-read."""
    tabular = set(config.system()["discovery"].get("tabular_extensions", [])) | {".gsheet"}
    integ = [f for f in to_read if f.extension in tabular and is_integrated(f)]
    if not integ or "raw_files" in (datasets or ()):
        return read(to_read), None
    first_ids = {f.file_id for f in integ} | {f.file_id for f in to_read if _collar_named(f)
                                              or any(t in f.name.lower() for t in ("survey", "surveys"))}
    d1 = read([f for f in to_read if f.file_id in first_ids])
    info: dict[str, Any] = {"files": [f.name for f in integ], "status": "NO_COVERAGE", "holes_covered": 0,
                            "sample_files": [], "readings_checked": 0, "readings_found": 0, "covered_files": 0}
    rest = [f for f in to_read if f.file_id not in first_ids]
    if d1.not_read:
        return _merge_disc([d1, read(rest)]), info
    t1 = _normalise_tables(_merge_disc([pre, d1]) if pre is not None else d1, files, ov, None, connector)
    known = set(t1["collars_all"]["Hole_ID"]) if len(t1["collars_all"]) else set()
    integ_ids = {f.file_id for f in integ}
    ri = t1["readings"]
    sub = {**t1, "readings": ri[ri["Source_File_ID"].isin(integ_ids)] if len(ri) else ri}
    cover = _reading_sets(sub)
    info["holes_covered"] = len(cover)
    if not cover:
        return _merge_disc([d1, read(rest)]), info
    per_hole: dict[str, list[SourceFile]] = {}
    for f in rest:
        if f.extension not in tabular or not re.search(PXRF_KW, f.full_path, re.I):
            continue  # only pXRF files (by name / folder) can be covered - never logs or other tables
        hs = holes_in_paths([f.full_path], known | set(cover))
        if len(hs) == 1 and next(iter(hs)) in cover:
            per_hole.setdefault(next(iter(hs)), []).append(f)
    if not per_hole:
        return _merge_disc([d1, read(rest)]), info
    n_sample = int(config.system()["discovery"].get("integrated_sample_files", 2))
    sample = [sorted(fs, key=lambda f: f.full_path)[0] for _, fs in sorted(per_hole.items())][:n_sample]
    info["sample_files"] = [f.name for f in sample]
    d2 = read(sample)
    t2 = _normalise_tables(d2, files, ov, None, connector, known_extra=known | set(cover))
    ok, found, n = _contained(_reading_sets(t2), cover)
    info.update(readings_checked=n, readings_found=found, status="VALIDATED" if ok else "NOT_VALIDATED")
    sampled = {f.file_id for f in sample}
    covered = {f.file_id for fs in per_hole.values() for f in fs} - sampled if ok else set()
    info["covered_files"] = len(covered)
    d3 = read([f for f in rest if f.file_id not in sampled and f.file_id not in covered])
    for f in rest:
        if f.file_id in covered:
            d3.file_reports.append({"file_id": f.file_id, "path": f.full_path, "mime_type": f.mime_type,
                                    "status": "COVERED_BY_INTEGRATED", "tables": [],
                                    "reason": f"all readings of this hole are in the validated integrated table "
                                              f"({found}/{n} sampled readings found); not read again"})
    return _merge_disc([d1, d2, d3]), info


def stage_budgets() -> dict[str, Any]:
    """Stage time budgets (config `stages`); a function so that tests can replace it."""
    return dict(config.system().get("stages") or {})


class StageClock:
    """Independent time budgets per stage inside the job deadline (config `stages`). A stage's
    deadline is the earlier of its own budget and the job deadline minus the time reserved for
    the stages after it. `expired()` is checked between folders / files / rasters - a stage stops
    safely and reports what it did not do."""

    def __init__(self, deadline: float | None = None, budgets: dict[str, Any] | None = None):
        # deadline: wall-clock time (time.time()) of the job limit, or None (no job limit)
        self.end = None if deadline is None else time.monotonic() + (deadline - time.time())
        self.budgets = budgets if budgets is not None else stage_budgets()
        self.until: float | None = None
        self.stage: str | None = None
        self.expired_stages: list[str] = []

    def deadline_for(self, stage: str) -> float:
        b = self.budgets.get(stage) or {}
        own = time.monotonic() + float(b.get("budget_s", 1e9)) if isinstance(b, dict) else time.monotonic() + 1e9
        if self.end is not None:
            own = min(own, self.end - float(b.get("reserve_s", 0) if isinstance(b, dict) else 0))
        return own

    def start(self, stage: str) -> None:
        self.stage, self.until = stage, self.deadline_for(stage)

    def expired(self) -> bool:
        if self.until is not None and time.monotonic() >= self.until:
            if self.stage and self.stage not in self.expired_stages:
                self.expired_stages.append(self.stage)
            return True
        return False

    def remaining(self) -> float:
        return float("inf") if self.end is None else self.end - time.monotonic()

    def can_start_terrain(self) -> bool:
        return self.remaining() >= float(self.budgets.get("min_terrain_s", 45))


# ----------------------------------------------------------------------------- diagnostics
RESOLUTIONS = {
    "internal": "A processing step failed on this data (a software defect, not a problem of your access). What was "
                "read before the failure is listed below. Send the diagnostic ID to the maintainer: the server log "
                "holds the code location under the same ID (no data values).",
    "memory": "The server ran out of memory at this step (the instance has limited RAM). Large workbooks or CSV "
              "files are listed below with their status: export only the needed sheet / columns, or split the "
              "file. A larger instance is a paid option and needs approval.",
    "timeout": "The run exceeded the processing time limit. Retry; if it repeats, the listed large files are the "
               "likely cause.",
    "cancelled": "The run was cancelled. Nothing was stored; the previous model (if any) is unchanged.",
    "input": "Check the link and the folder content described in the message.",
    "drive": "See the Google Drive access diagnostics below.",
}


def code_location(exc: BaseException, depth: int = 6) -> list[str]:
    """Where an exception happened: the application's own frames (file:line function) and the
    library function reached last. Code locations only - never messages or data values."""
    frames = traceback.extract_tb(exc.__traceback__)
    norm = [(f.filename.replace("\\", "/"), f.lineno, f.name) for f in frames]
    out = [f"{fn.rsplit('/ngm3d/', 1)[-1]}:{ln} {name}" for fn, ln, name in norm if "/ngm3d/" in fn][-depth:]
    if norm and "/ngm3d/" not in norm[-1][0]:
        fn, _, name = norm[-1]
        out.append(f"[{fn.rsplit('/', 2)[-2] if fn.count('/') >= 2 else fn}] {name}")
    return out


class _RunState:
    """How far a run got: the basis of the report when it fails or stops."""

    def __init__(self) -> None:
        self.root = None
        self.listing: dict[str, Any] = {}
        self.disc: DiscoveryResult | None = None
        self.files: list[SourceFile] = []
        self.files_read = 0
        self.item: str | None = None  # file being processed - shown to the signed-in user only
        self.delivered: ModelResult | None = None  # drillhole model already handed out (progressive)
        self.plan: Plan | None = None  # targeted discovery plan (folder IDs in memory only)
        self.terrain_roots: list[dict] = []
        self.skipped_stages: list[str] = []  # stages not started (job time limit too close)
        self.terrain_status: str | None = None
        self.terrain_phases: dict = {}
        self.terrain_diag: dict | None = None  # v5.2: the diagnostic of a terrain stage that failed before pXRF
        self.selection = None  # discovery.provenance.Selection (dataset of every table file)
        # stage B / C time split (v4.5): download, workbook open, sheet rows, header detection,
        # classification, normalisation, QA/QC + dedupe, coordinates, serialisation - seconds
        self.read_timer: dict[str, float] = {}
        self.early: dict[str, Any] | None = None  # v4.7 DEM-first precheck (collar CRS, repository DEMs)


def _diagnostic(diag_id: str, category: str, step: _Progress, st: _RunState, exc: BaseException | None,
                t0: float, resolution: str | None = None) -> dict[str, Any]:
    rss, peak = memory_mb()
    cm = memory_now()  # v4.8: the container's memory (cgroup) next to this process's RSS
    health = st.listing
    d: dict[str, Any] = {
        "container_mb": cm.get("container_mb"), "container_peak_mb": cm.get("container_peak_mb"),
        "container_limit_mb": cm.get("container_limit_mb"),
        "id": diag_id, "category": category, "stage": step.stage or step.failed_stage, "last_ok": step.last_ok,
        "exception_type": type(exc).__name__ if exc is not None else None, "code": getattr(exc, "code", None),
        "location": code_location(exc) if exc is not None and category in ("internal", "memory") else [],
        "item": st.item, "files_listed": len(st.files), "files_read": st.files_read,
        "seconds": round(time.perf_counter() - t0, 1), "rss_mb": rss, "peak_rss_mb": peak,
        "resolution": RESOLUTIONS.get(category, "") if resolution is None else resolution,
        "drive_requests": (health.get("requests") or {}).get("requests"),
        "drive_backend_errors": (health.get("requests") or {}).get("backend_errors"),
        "drive_strategy": health.get("listing_mode"), "drive_circuit_open": health.get("circuit_open")}
    if exc is not None:  # shown to the signed-in user only (it may quote a cell value); never logged
        d["message"] = scrub_secrets(str(getattr(exc, "message", None) or exc))[:300]
    detail = getattr(exc, "detail", None)
    if isinstance(detail, dict):  # Google Drive: the failed request (method, parameter names, status...) and strategies
        if isinstance(detail.get("request"), dict):
            d["drive_request"] = dict(detail["request"])
        if detail.get("modes_tried"):
            d["drive_strategies_tried"] = list(detail["modes_tried"])
    return d


def public_diagnostic(d: dict | None) -> dict[str, Any]:
    """A diagnostic as the signed-in user sees it: without code locations (those are in the server
    log under the same diagnostic ID)."""
    if not d:
        return {}
    out = {k: v for k, v in d.items() if k != "location"}
    if isinstance(out.get("terrain"), dict):
        out["terrain"] = {k: v for k, v in out["terrain"].items() if k != "location"}
    return out


def _failed_discovery(connector: SourceConnector, st: _RunState, issues: list[dict], diag: dict) -> dict[str, Any]:
    """The Discovery & Processing report of a run that failed: what was reached, read and refused."""
    listing = {k: v for k, v in st.listing.items() if k not in ("access_issues", "file_tiers", "paths")}
    access = list(issues) + [dict(i) for i in st.listing.get("access_issues", [])]
    if st.disc is not None:
        access += [dict(i) for i in st.disc.access_issues]
    steps: list[dict[str, Any]] = []
    if st.root is not None:
        steps.append({"key": "project", "state": "done", "count": None, "detail": st.root.name})
    if st.listing:
        steps.append({"key": "listing", "state": "done", "count": st.listing.get("kept"),
                      "detail": f"{st.listing.get('folders', 0)} folders, {st.listing.get('items', 0)} items listed"})
    if st.disc is not None:
        kinds = ", ".join(f"{k} {v}" for k, v in sorted(st.disc.kinds_summary().items()))
        steps.append({"key": "read_tables", "state": "done", "count": len(st.disc.file_reports),
                      "detail": f"{len(st.disc.tables)} tables ({kinds or 'none'})"})
    steps.append({"key": "failed_stage", "state": "missing", "count": None,
                  "detail": f"{diag.get('stage') or '?'}: {diag.get('exception_type') or diag.get('code') or ''} "
                            f"(diagnostic {diag.get('id')})"})
    files = [{"path": r.get("path"), "status": r.get("status"), "tables": len(r.get("tables") or []),
              "limit": r.get("limit"), "limits": [x.get("message") for x in r.get("limits") or []],
              "sheet_errors": r.get("sheet_errors") or []}
             for r in (st.disc.file_reports if st.disc is not None else [])][:500]
    return {"source_type": getattr(connector, "source_type", ""), "steps": steps, "listing": listing,
            "access_issues": access, "run_status": "FAILED", "diagnostic": public_diagnostic(diag),
            "file_reports": files, "plan": st.plan.report() if st.plan is not None else {},
            "unlisted_paths": list(st.listing.get("unlisted_paths") or [])[:300]}


def _log_run(result: "ModelResult", d: dict[str, Any]) -> None:
    """One structured line per run - run ID, codes, counts, timing, memory, code location; no
    names, links, Drive IDs, values or messages."""
    s = result.summary or {}
    rq = d.get("drive_request") or {}
    line = ("run diag=%s status=%s code=%s run_status=%s category=%s stage=%s last_ok=%s exception=%s "
            "seconds=%s rss_mb=%s peak_mb=%s container_mb=%s container_peak_mb=%s container_limit_mb=%s "
            "files_listed=%s files_read=%s drive_issues=%s drive_requests=%s "
            "drive_backend_errors=%s drive_strategy=%s drive_circuit_open=%s drive_failed=%s location=%s")
    args = (d.get("id"), result.status, result.error_code, s.get("run_status") or ("FAILED" if not result.ok else None),
            d.get("category"), d.get("stage"), d.get("last_ok"), d.get("exception_type"), d.get("seconds"),
            d.get("rss_mb"), d.get("peak_rss_mb"), d.get("container_mb"), d.get("container_peak_mb"),
            d.get("container_limit_mb"), d.get("files_listed"), d.get("files_read"),
            s.get("access_issues_by_category") or d.get("drive_category") or {}, d.get("drive_requests"),
            d.get("drive_backend_errors"), d.get("drive_strategy"), d.get("drive_circuit_open"),
            f"{rq.get('method')}/{rq.get('strategy') or '-'}/http{rq.get('http_status')}/{rq.get('reason') or '-'}"
            if rq else "-", " <- ".join(reversed(d.get("location") or [])) or "-")
    (log.error if d.get("category") in ("internal", "memory") else log.info)(line, *args)


# ----------------------------------------------------------------------------- entry point
def process(connector: SourceConnector, req: ProcessRequest, progress: ProgressFn | None = None,
            cancelled: Callable[[], bool] | None = None,
            on_model: Callable[["ModelResult"], None] | None = None, deadline: float | None = None,
            area: str | None = None, retain: bool = False,
            on_early: Callable[[dict[str, Any]], None] | None = None,
            crs_provider: Callable[[], dict[str, Any] | None] | None = None,
            stages: RunStages | None = None) -> ModelResult:
    """Run the whole live pipeline. Never raises for data or access problems: the outcome is
    in ModelResult.status / error_code / message (messages contain no credentials); a failed
    run carries `diagnostic` and the Discovery & Processing report of what it reached.
    `cancelled()` returning True stops the run at the next step (status FAILED, CANCELLED).
    `on_model(result)` receives the drillhole + pXRF model as soon as it exists - before terrain
    is searched or read - so it can be shown at once; the returned result is the final one.
    `deadline` (time.time() of the job limit) bounds every stage (StageClock); `area` selects the
    exploration area whose terrain is read first (default: the largest collar group); `retain`
    keeps a packed context in `result.retained` for terrain_update (session memory only).
    v4.7 DEM-first: `on_early(info)` receives the collar CRS evidence and the central-repository DEM
    candidates right after the collar / survey tables are read - before the long pXRF reading - and
    `crs_provider()` returns a collar CRS the user confirmed meanwhile (applied before the model is
    normalised, or at the latest before terrain).
    v5.2: `stages` = the coordinator's RunStages of a run made of several engine steps (the server's
    one-click job); without it this call has its own and ends its validation stage itself."""
    return _run("import", connector, progress, cancelled, deadline,
                lambda step, st, clock, diag_id, t0: _process(connector, req, step, st, on_model, diag_id, t0,
                                                              clock, area, retain, on_early, crs_provider),
                stages)


def terrain_update(connector: SourceConnector, retained: dict[str, Any], area: str | None = None,
                   progress: ProgressFn | None = None, cancelled: Callable[[], bool] | None = None,
                   deadline: float | None = None, crs: dict[str, Any] | None = None,
                   dem: str | None = None,
                   crs_provider: Callable[[], dict[str, Any] | None] | None = None,
                   model: ModelResult | None = None, stages: RunStages | None = None) -> ModelResult:
    """Retry the terrain stages, or load the terrain of another exploration area, for the model
    of a previous run - without re-reading the drillhole files: the normalised tables come from
    `retained` (process(..., retain=True)). Terrain already loaded for other areas is kept.
    v4.6: `crs` = the collar CRS the user confirmed ({"epsg", "confirmed_by"}) - applied to this
    session's model only; `dem` = the repository DEM the user chose when the project match was
    ambiguous (file ID). v5.0: `crs_provider` - a collar CRS confirmed while this step runs (one-click run);
    `model` = the session's model of `retained`: another area's terrain is added to it without rebuilding
    the drillhole model when `area_reuse` allows it."""
    return _run("terrain", connector, progress, cancelled, deadline,
                lambda step, st, clock, diag_id, t0: _terrain_retry(connector, retained, area, step, st, diag_id,
                                                                    t0, clock, crs, dem, crs_provider, model),
                stages)


def area_reuse(retained: dict[str, Any] | None, area: str | None, crs: dict[str, Any] | None = None,
               dem: str | None = None, model: ModelResult | None = None) -> bool:
    """v5.0: may this terrain step load an area's terrain onto the session's model WITHOUT rebuilding the
    drillhole model? Only for an area request with the area of each hole known, no collar CRS or DEM choice
    to apply, terrain already read for this model, and the model built from exactly these tables (same
    collar CRS). The server sizes the job's memory estimate with the same answer."""
    if not area or not retained or model is None or not model.ok or (crs and crs.get("epsg")) or dem:
        return False
    c, t = retained.get("ctx") or {}, retained.get("tables") or {}
    prev = c.get("terrain")
    if not c.get("hole_areas") or prev is None or prev.status in ("PENDING", "NOT_STARTED", "DISABLED"):
        return False
    kind, crs_now = t.get("crs", (None, None))
    if (t.get("collars") or (None,))[0] != "frame" or kind != "value":
        return False
    return (model.geo_context.get("crs") or {}).get("epsg") == (crs_now or {}).get("epsg")


def _run(kind: str, connector: SourceConnector, progress, cancelled, deadline, body,
         stages: RunStages | None = None) -> ModelResult:
    timings: dict[str, float] = {}
    meter = getattr(connector, "metrics", None)
    own = stages is None
    tracker = RunStages(memory=memory_now) if own else stages
    step = _Progress(progress, timings, cancelled, meter if callable(meter) else None, tracker)
    st = _RunState()
    clock = StageClock(deadline)
    diag_id = secrets.token_hex(4)
    if hasattr(connector, "diag_id"):  # Drive request log lines carry the run's diagnostic ID
        connector.diag_id = diag_id
    t0 = time.perf_counter()
    try:
        result = body(step, st, clock, diag_id, t0)
        result.diagnostic = {**_diagnostic(diag_id, "ok", step, st, None, t0, ""), **result.diagnostic}
    except SourceAccessError as exc:
        health = getattr(connector, "listing_health", None)
        if callable(health):  # request counters and strategy health up to the failure
            st.listing.update(health(st.root))
        result = ModelResult("FAILED", scrub_secrets(exc.message), exc.code)
        issue = {**(exc.detail or {}), "code": exc.code, "message": scrub_secrets(exc.message)}
        issue.setdefault("resolution", RESOLUTION.get(exc.code, ""))
        issue.setdefault("final_status", "FAILED")
        issue.setdefault("essential", True)
        result.diagnostic = _diagnostic(diag_id, "drive", step, st, exc, t0, issue["resolution"])
        result.diagnostic["drive_category"] = issue.get("category")
        result.discovery = _failed_discovery(connector, st, [issue], result.diagnostic)
    except ProcessingError as exc:
        cat = {"CANCELLED": "cancelled", "TIME_LIMIT": "timeout"}.get(exc.code, "input")
        result = ModelResult("FAILED", scrub_secrets(exc.message), exc.code)
        result.diagnostic = _diagnostic(diag_id, cat, step, st, exc, t0)
        result.discovery = _failed_discovery(connector, st, [], result.diagnostic)
    except ReadLimit as exc:  # raised only for a cancellation during terrain reads
        result = ModelResult("FAILED", "Processing was cancelled. Nothing was stored; the previous model "
                                       "(if any) is unchanged.", "CANCELLED")
        result.diagnostic = _diagnostic(diag_id, "cancelled", step, st, exc, t0)
        result.discovery = _failed_discovery(connector, st, [], result.diagnostic)
    except MemoryBudgetExceeded as exc:  # v5.0: a rebuild not started inside a step (the session's model stays)
        result = ModelResult("FAILED", memory_refusal(exc.decision), "MEMORY_BUDGET")
        result.diagnostic = _diagnostic(diag_id, "memory", step, st, exc, t0)
        result.discovery = _failed_discovery(connector, st, [], result.diagnostic)
    except MemoryError as exc:
        gc.collect()
        result = ModelResult("FAILED", f"The server ran out of memory during '{step.stage}' (diagnostic ID "
                                       f"{diag_id}). Nothing was stored; the previous model (if any) is unchanged.",
                             "OUT_OF_MEMORY")
        result.diagnostic = _diagnostic(diag_id, "memory", step, st, exc, t0)
        result.discovery = _failed_discovery(connector, st, [], result.diagnostic)
    except Exception as exc:  # unexpected: the report names stage, exception type and code location
        result = ModelResult("FAILED", f"Internal processing error during '{step.stage}' ({type(exc).__name__}, "
                                       f"diagnostic ID {diag_id}). Nothing was stored; the previous model (if any) "
                                       "is unchanged.", "INTERNAL_ERROR")
        result.diagnostic = _diagnostic(diag_id, "internal", step, st, exc, t0)
        result.discovery = _failed_discovery(connector, st, [], result.diagnostic)
    failed_stage = step.stage
    step.close()
    _end_stages(tracker, result, failed_stage, own)
    result.timings = timings
    perf = _stage_report(step, st, result, failed_stage)
    result.diagnostic["stages"] = perf
    if isinstance(result.discovery, dict):
        result.discovery["stages"] = perf
    if result.summary:
        result.summary["stages"] = perf
    _log_stages(kind, result.diagnostic.get("id"), perf)
    _log_run(result, result.diagnostic)
    return result


def _end_stages(tracker: RunStages, result: ModelResult, failed_stage: str | None, own: bool) -> None:
    """v5.2: the stage states at the end of one engine step. A failed step marks its stage FAILED (with the
    reason) and the stages it never reached BLOCKED by it. A successful step closes its running stages. The
    final validation is marked here only for a standalone call; the server's one-click job marks it when
    every follow-up step has ended."""
    try:
        if not result.ok:
            key = STEP_STAGE.get(failed_stage or "") or tracker.current or "discovery"
            why = f"{result.error_code or result.status}: {scrub_secrets(result.message)[:300]}"
            if tracker.state(key) not in ("FAILED",):
                tracker.done(key, "FAILED", why)
            if own:
                for k in [x["key"] for x in tracker.snapshot()["stages"] if x["state"] in ("PENDING", "RUNNING")]:
                    if k != "validation":
                        tracker.done(k, "BLOCKED", f"not reached: the {key} stage did not complete")
        tracker.close_running()
        tracker.step("validate_run")
        if result.summary:
            tracker.info("validation", run_status=result.summary.get("run_status"),
                         run_label=result.summary.get("run_label"))
        if own:
            run_status = (result.summary or {}).get("run_status") if result.ok else "FAILED"
            label = (result.summary or {}).get("run_label") or run_status or result.status
            tracker.done("validation", outcome_state(run_status), "" if run_status == "COMPLETE_SUCCESS" else
                         (label if result.ok else f"{result.error_code or result.status}"))
    except Exception as exc:  # noqa: BLE001 - the stage display never changes the result
        log.warning("stage tracker end failed exception=%s", type(exc).__name__)
    result.run_stages = tracker.snapshot()
    if result.summary:
        result.summary["run_stages"] = result.run_stages


def _publish(ctx: dict[str, Any], built: dict[str, Any], st: "_RunState", on_model) -> ModelResult | None:
    """C: the drillhole + pXRF model, handed out before any terrain work."""
    result = _assemble(ctx, built)
    if on_model is not None and result.ok:
        result.phase = "drillholes"
        st.delivered = result
        on_model(result)
    return result


def _process(connector: SourceConnector, req: ProcessRequest, step: _Progress, st: _RunState,
             on_model: Callable[["ModelResult"], None] | None = None, diag_id: str = "",
             t0: float = 0.0, clock: StageClock | None = None, area: str | None = None,
             retain: bool = False, on_early: Callable[[dict[str, Any]], None] | None = None,
             crs_provider: Callable[[], dict[str, Any] | None] | None = None) -> ModelResult:
    clock = clock or StageClock()
    step("validate_url")
    try:
        parse_drive_url(req.source_url)
    except InvalidSourceURL as exc:
        raise ProcessingError("INVALID_URL", f"{exc}. Paste a Google Drive folder link "
                              "(https://drive.google.com/drive/folders/...).") from None

    step("verify_access")
    root = connector.resolve(req.source_url)
    st.root = root
    ov = Overrides.from_dict(req.mapping)
    filt = _hole_filter(req.holes)

    # A: drillhole discovery - locate the drilling folder(s) of a master / acquisition folder by
    # folder names, then list them (terrain folders are deferred to D, other topics not entered)
    step("discover_drillholes")
    clock.start("discover_drillholes")
    listing = st.listing
    plan = locate_drilling(connector, root, stop=clock.expired,
                  progress=lambda n: step("discover_drillholes", f"{n} folders"))
    st.plan = plan
    starts = ([(fid, path, TIER_PRIORITY) for fid, path in plan.drilling] if plan.mode == "targeted" else None)
    files = [] if plan.mode == "targeted" and not starts else connector.list_tree(
        root, keep_file, None, listing, progress=lambda nf, nk: step("discover_drillholes", f"{nf} folders · {nk} files"),
        scope=TargetedScope(), starts=starts, stop=clock.expired)
    st.files = files
    if plan.stopped:  # folders the drilling search did not reach: reported, never treated as empty
        listing["unlisted_paths"] = list(listing.get("unlisted_paths") or []) + list(plan.unscanned)
    listing["access_issues"] = list(plan.issues) + list(listing.get("access_issues") or [])
    listing["plan"] = plan.report()
    listing["folders"] = (listing.get("folders") or 0) + (plan.folders_listed if plan.mode == "targeted" else 0)
    terrain_roots = _terrain_roots(plan, listing)
    st.terrain_roots = terrain_roots
    file_tiers: dict[str, int] = listing.pop("file_tiers", {}) or {}
    manifest_files = [f.manifest_entry() for f in sorted(files, key=lambda f: (f.path, f.name, f.file_id))]
    if not files and listing.get("unlisted_paths"):  # never reported as an empty folder
        raise ProcessingError(
            "TIME_LIMIT", f"The drillhole search stopped at its time budget before the drilling data could be listed "
                          f"({len(listing['unlisted_paths'])} folder(s) not listed - see Discovery & Processing; they "
                          "were not treated as empty). Retry, or link the drilling folder directly.")
    if not files and not terrain_roots and not plan.loose_files:
        raise ProcessingError("EMPTY_SOURCE", f"No data files (tables or rasters) were found under '{root.name}'. "
                                              "Check that the link points to the project folder.")
    incomplete: list[str] = []
    if listing.get("unlisted_paths") or plan.stopped:
        incomplete.append("A")

    # source selection (v4.5): actual field acquisition of the latest field year by default; planning,
    # processing / QA-QC products, historical data and files marked for deletion are listed, not read
    sel = select_sources(files, req.datasets)
    st.selection = sel
    planned_ids_files = {e["file"].file_id for e in sel.excluded
                         if e["dataset"] == "planned" and _collar_named(e["file"])}  # planned hole IDs only
    to_read = sel.selected + [e["file"] for e in sel.excluded if e["file"].file_id in planned_ids_files]

    def kind_for(sf: SourceFile, sheet: str | None) -> str | None:
        return "collar_planned" if sf.file_id in planned_ids_files else ov.kind_for(sf, sheet)

    # v4.7 DEM-first precheck: the central DEM repository (listing only). v5.2: the project's terrain folders
    # are listed here too - project discovery is complete before the collars are read, and the DEM and the
    # orthophoto are processed right after the collars (before the long pXRF reading)
    terrain_on = config.raster_terrain()
    early_ctx: dict[str, Any] = {"root": root, "req": req, "files": files, "file_classes": dict(sel.classes),
                                 "terrain_files": [f for f in files if is_terrain_file(f)] + list(plan.loose_files),
                                 "terrain_roots": terrain_roots, "terrain_listed": not terrain_roots,
                                 "terrain_listing": {}, "listing": listing, "incomplete": incomplete}
    if repository_urls() and terrain_on:
        clock.start("dem_precheck")
        try:
            _scan_dem_repositories(connector, early_ctx, step, clock)
        except SourceAccessError:
            raise
        except Exception as exc:  # noqa: BLE001 - the repository is retried at the terrain stage
            log.warning("dem precheck failed exception=%s", type(exc).__name__)
            early_ctx.pop("repository_scanned", None)
    if terrain_on and terrain_roots:
        clock.start("terrain_search")
        _list_terrain(connector, early_ctx, step, clock)
    n_rasters = sum(1 for f in early_ctx["terrain_files"] if is_raster(f))
    disc_info = {"folders": listing.get("folders"), "table_files": len(files), "selected": len(to_read),
                 "rasters": n_rasters}
    if listing.get("unlisted_paths") or plan.stopped or not early_ctx["terrain_listed"]:
        step.mark("discovery", "PARTIAL", f"{len(listing.get('unlisted_paths') or [])} drilling folder(s) and "
                  f"{len((early_ctx['terrain_listing'] or {}).get('unlisted_paths') or [])} terrain folder(s) not "
                  "listed within the time budget (not treated as empty)", **disc_info)
    else:
        step.mark("discovery", "COMPLETED", "", **disc_info)

    # 2: collar / survey tables (bounded, in memory) and the collar CRS
    first = [f for f in to_read if _first_named(f)]
    rest = [f for f in to_read if not _first_named(f)]
    cur = {"step": "read_collars", "before": 0, "n": len(first)}
    step("read_collars", f"0/{len(first)}")
    step.stages.files("collars", 0, len(first))
    clock.start("read_tables")

    def on_file(i: int, n: int, sf: SourceFile) -> None:
        st.item, st.files_read = sf.full_path, cur["before"] + i - 1
        key = "collars" if cur["step"] == "read_collars" else "pxrf"
        step.stages.files(key, i, cur["n"])
        step(cur["step"], f"{i}/{cur['n']}")

    def read(batch: list[SourceFile]) -> DiscoveryResult:
        return discover(_collars_first(batch), connector.fetch, exclude=ov.is_excluded, column_map=ov.column_map_for,
                        kind_for=kind_for, on_file=on_file, stop=clock.expired, timer=st.read_timer)
    disc_first = read(first) if first else DiscoveryResult()
    early = _early_info(disc_first, ov, early_ctx, connector)
    st.early = early
    if on_early is not None:
        try:
            on_early(early)
        except Exception:  # noqa: BLE001 - a display callback never breaks processing
            pass
    step("normalise_collars")
    confirmed = crs_provider() if crs_provider is not None else None
    if confirmed and confirmed.get("epsg") and not (req.mapping or {}).get("crs"):
        req = _with_crs(req, confirmed)
        ov = Overrides.from_dict(req.mapping)
    early_t = _collar_tables(disc_first, files, ov, filt, connector, sel.classes)
    n_xy = int((early_t["collars"]["Easting"].notna() & early_t["collars"]["Northing"].notna()).sum()) \
        if len(early_t["collars"]) else 0
    ecrs = early_t["crs"]
    crs_ok = bool(ecrs.get("status") in CONFIRMED_CRS and ecrs.get("epsg"))
    col_info = {"collar_tables": len(disc_first.by_kind("collar")), "survey_tables": len(disc_first.by_kind("survey")),
                "collars": int(len(early_t["collars"])), "collars_xy": n_xy,
                "collars_measured_z": int(early_t["collars"]["Elevation"].notna().sum()) if len(early_t["collars"]) else 0,
                "crs_status": ecrs.get("status"), "crs_epsg": ecrs.get("epsg")}
    if not n_xy:
        step.mark("collars", "PARTIAL", "no collar coordinates in the collar / survey tables read so far - collar "
                  "sheets of other workbooks are read with the pXRF files", **col_info)
    elif not crs_ok:
        step.mark("collars", "PARTIAL", f"collar coordinate system {ecrs.get('status') or 'UNKNOWN'}: confirm the "
                  "collar EPSG - the DEM and orthophoto wait for it (never guessed)", **col_info)
    else:
        step.mark("collars", "COMPLETED", "", **col_info)

    # 3-4: DEM and orthophoto right after the collars (v5.2) when the collar CRS is known; otherwise they wait
    candidates = terrain_on and (bool(terrain_roots) or any(is_raster(f) for f in early_ctx["terrain_files"])
                                 or bool(repository_urls()))
    early_terrain: TerrainResult | None = None
    early_ctx["ov"] = ov
    if candidates and crs_ok and n_xy and area is None:
        early_terrain = _early_terrain(connector, early_t, early_ctx, step, st, clock, diag_id, t0)
    elif candidates:
        why = ("waiting for collar coordinates (read with the pXRF workbooks)" if not n_xy else
               "waiting for the collar coordinate system (confirm the EPSG; never guessed)" if not crs_ok else
               "the selected area's terrain is read after the drillhole model")
        step.stages.wait("dem", why)
        step.stages.wait("ortho", why)
    elif not terrain_on:
        for k in ("dem", "ortho"):
            step.mark(k, "SKIPPED", "raster terrain is switched off on this server (NGM_RASTER_TERRAIN=0)")
    else:
        step.mark("dem", "SKIPPED", "NOT_FOUND: no DEM/DTM/DSM raster in the project folders and no DEM repository "
                                    "configured")
        step.mark("ortho", "SKIPPED", "NOT_FOUND: no RGB orthophoto raster in the project folders")

    # 5: drillhole geometry - trajectories from the collars (with DEM-derived elevations) and surveys
    step("build_geometry")
    _mark_geometry(step, early_t, early_terrain, ov)
    early_holes = {h for h in early_t["collars"]["Hole_ID"] if isinstance(h, str)} if len(early_t["collars"]) else set()
    del early_t
    release_memory()

    # 6: pXRF tables, one file at a time (bounded, in memory)
    cur.update(step="read_tables", before=len(first), n=len(rest))
    step("read_tables", f"0/{len(rest)}")
    step.stages.files("pxrf", 0, len(rest))
    disc_rest, integrated = _read_with_integrated(read, rest, files, ov, connector, req.datasets, pre=disc_first)
    disc = _merge_disc([disc_first, disc_rest])
    if integrated:
        sel.integrated = integrated
    _report_selection(disc, sel, planned_ids_files)
    st.disc, st.item, st.files_read = disc, None, len(disc.file_reports)
    if disc.not_read:
        incomplete.append("B")
    gc.collect()  # file bytes and raw grids of the read phase are released here

    # a collar CRS the user confirmed during the read stage applies to the whole model
    confirmed = crs_provider() if crs_provider is not None else None
    if confirmed and confirmed.get("epsg") and not (req.mapping or {}).get("crs"):
        req = _with_crs(req, confirmed)
        ov = Overrides.from_dict(req.mapping)
    step("normalise")
    with timed(st.read_timer, "normalisation"):
        tables = _normalise_tables(disc, files, ov, filt, connector, file_classes=sel.classes, release=True)
    disc = _light_disc(disc)  # raw table grids are not needed after normalisation: release them now
    st.disc = disc
    release_memory()
    ctx = {"root": root, "req": req, "ov": ov, "filt": filt, "files": files, "manifest_files": manifest_files,
           "provenance": sel.report(), "file_classes": dict(sel.classes), "timer": st.read_timer,
           "planned_id_files": sorted(planned_ids_files),
           "listing": listing, "file_tiers": file_tiers, "disc": disc, "other_paths": listing.pop("paths", []),
           "source_fp": fingerprint([(f["file_id"], f["checksum"] or f["modified_time"] or f["size"])
                                     for f in manifest_files] + [sorted(req.holes or []), ov.raw]),
           "incomplete": incomplete, "plan": plan.report(), "terrain_roots": terrain_roots,
           "terrain_files": early_ctx["terrain_files"], "terrain_listed": early_ctx["terrain_listed"],
           "terrain_listing": early_ctx["terrain_listing"], "crs_provider": crs_provider, "early": early,
           "ip_folders": list(plan.geophysics), "ip_files": [f for f in files if is_grid_file(f)],
           "ip_mode": plan.mode}
    for k in ("repository", "repository_report", "repository_scanned", "repository_file_ids"):  # the precheck's repository search
        if k in early_ctx:
            ctx[k] = early_ctx[k]
    if not ctx["terrain_listed"]:
        incomplete.append("D")

    if not terrain_on:  # project rasters switched off by the deployment
        pending = raster_terrain_disabled()
    elif early_terrain is not None:
        pending = early_terrain
    else:
        pending = TerrainResult(status="PENDING" if candidates else "NO_TERRAIN",
                                message="Terrain is searched and read after the drillhole model is shown." if candidates
                                else "No raster (DEM, DSM or orthophoto) was found under the folder.")
        if not candidates:
            pending.dem_diagnosis = dem_diagnosis(pending, 0, False)
    # v4.9: a collar CRS confirmed while the tables were normalised is applied before the model is built
    crs_late = _apply_late_crs(tables, ctx)
    if early_terrain is not None:
        # v5.2: the terrain read before pXRF stays valid unless the collar CRS changed meanwhile or collars that
        # need a DEM elevation appeared in the pXRF workbooks (then the terrain is read again for the final collars)
        new = _collars_needing_dem(tables, early_holes)
        if crs_late or new:
            why = ("the collar CRS was confirmed during the pXRF reading" if crs_late else
                   f"{new} collar(s) without a measured elevation were found in the pXRF workbooks")
            step.stages.wait("dem", f"read again: {why}")
            step.stages.wait("ortho", f"read again: {why}")
            ctx["crs_late"] = crs_late
            early_terrain = None
            pending = TerrainResult(status="PENDING", message=f"Terrain is read again: {why}.")
    if early_terrain is not None:
        frames = (_pack_frames(tables) or False) if retain else None  # v4.8: packed before the model is built
        step("qaqc_xyz")
        built = _finish(tables, early_terrain, ctx)
        _mark_pxrf(step, built, disc)
        step("build_model")
        final = _assemble(ctx, built)
        if early_terrain.status == "FAILED" and getattr(st, "terrain_diag", None):
            final = _terrain_stopped(final, "FAILED", early_terrain.message, st.terrain_diag)  # its diagnostic ID
        _mark_unified(step, final)
        final.phase = "complete"
        if retain and _retainable(final):
            final.retained = _retain(connector, tables, ctx, final, early_terrain, frames)
        return final

    # without a confirmed collar CRS: the drillhole model is published first and the terrain follows
    step("qaqc_xyz")
    built = _finish(tables, pending, ctx)
    _mark_pxrf(step, built, disc)
    step("build_model")
    result: ModelResult | None = None
    if on_model is not None and candidates:
        result = _publish(ctx, built, st, on_model)
    if not candidates:  # nothing to search for: the drillhole model is the final model
        final = result if result is not None else _assemble(ctx, built)
        _mark_unified(step, final)
        final.phase = "complete"
        if retain and _retainable(final):
            final.retained = _retain(connector, tables, ctx, final)
        return final

    # D-G: terrain search, DEM, orthophoto, DEM-derived collar elevations - optional: a failure or
    # a time budget here keeps the drillhole model and reports the terrain stage as incomplete
    return _terrain_stages(connector, tables, ctx, built, result, step, st, clock, diag_id, t0, area, retain)


def _collar_tables(disc: DiscoveryResult, files: list[SourceFile], ov: Overrides, filt, connector,
                   file_classes: dict[str, str] | None) -> dict[str, Any]:
    """v5.2: the collar, planned-collar and survey tables read so far, normalised on their own (the DEM and the
    drillhole geometry need them before pXRF). The final model normalises every table again."""
    only = DiscoveryResult(file_reports=disc.file_reports, content_sha256=disc.content_sha256,
                           access_issues=disc.access_issues, not_read=disc.not_read)
    only.tables = [t for t in disc.tables if t.kind in ("collar", "collar_planned", "survey")]
    return _normalise_tables(only, files, ov, filt, connector, file_classes=file_classes)


def _collars_needing_dem(tables: dict[str, Any], early_holes: set[str]) -> int:
    """Collars of the final tables that were not known when the terrain was read and have no elevation."""
    c = tables.get("collars")
    if c is None or not len(c):
        return 0
    need = c["Elevation"].isna() & c["Easting"].notna() & c["Northing"].notna()
    return int(sum(1 for h in c.loc[need, "Hole_ID"] if isinstance(h, str) and h not in early_holes))


def _list_terrain(connector, ctx: dict[str, Any], step: _Progress, clock: StageClock) -> None:
    """Terrain folders of the project (rasters only, photo folders not paged): into ctx terrain_files /
    terrain_listing / terrain_listed. A folder not listed is reported, never treated as empty."""
    step("terrain_search")
    tl: dict = {}
    found = connector.list_tree(
        ctx["root"], is_terrain_file, None, tl,
        progress=lambda nf, nk: step("terrain_search", f"{nf} folders · {nk} rasters"),
        scope=TerrainScope(), starts=[(t["id"], t["path"], TIER_PRIORITY) for t in ctx["terrain_roots"]],
        stop=clock.expired, media_cutoff=True) if ctx["terrain_roots"] else []
    tl.pop("paths", None)
    tl.pop("file_tiers", None)
    seen = {f.file_id for f in ctx["terrain_files"]}
    ctx["terrain_files"] = ctx["terrain_files"] + [f for f in found if f.file_id not in seen]
    ctx["terrain_listing"] = {k: v for k, v in tl.items() if k not in ("failed_requests",)}
    ctx["terrain_listed"] = not tl.get("unlisted_paths")
    for i in tl.get("access_issues") or []:  # a terrain folder that could not be listed
        ctx["listing"].setdefault("access_issues", []).append({**i, "stage": "D"})


def _early_terrain(connector, t: dict[str, Any], ctx: dict[str, Any], step: _Progress, st: "_RunState",
                   clock: StageClock, diag_id: str, t0: float) -> TerrainResult:
    """v5.2 stages 3-4: DEM (content check at the collars, collar elevations, overview terrain) and orthophoto
    (texture on the overview) for the collars read so far, before pXRF. A failure here never stops the run:
    the drillhole and pXRF stages go on without terrain (cancellation still stops the run)."""
    if not clock.can_start_terrain():
        st.skipped_stages = ["D", "E", "F", "G"]
        ctx["incomplete"] += ["D", "E", "F", "G"]
        terrain = TerrainResult(status="NOT_STARTED", message="Terrain was not started: the job time limit was "
                                                              "too close. Use 'Retry terrain' - the drillhole model "
                                                              "is kept.")
        _mark_terrain(step, terrain)
        return terrain
    try:
        _ensure_repository(connector, ctx, step, clock, t["crs"])
        step.stages.hold("dem", "ortho")
        step("terrain_inspect")
        terrain = build_terrain(connector, ctx["terrain_files"], t["collars"], t["crs"], ctx["ov"].terrain_roles,
                                progress=lambda d: step(step.stage or "terrain_inspect", d),
                                cancelled=step.cancelled, area_holes=None, phase=lambda name: step(name),
                                deadline=clock.deadline_for, repository=ctx.get("repository"))
        _terrain_notes(terrain, ctx, st)
    except (ProcessingError, ReadLimit):  # cancellation / time limit of the job
        raise
    except Exception as exc:  # noqa: BLE001 - incl. MemoryError and Drive errors: the run goes on without it
        gc.collect()
        d = _diagnostic(diag_id, "memory" if isinstance(exc, MemoryError) else "internal", step, st, exc, t0)
        log.error("terrain stage failed diag=%s exception=%s location=%s", diag_id, type(exc).__name__,
                  " <- ".join(reversed(d["location"])) or "-")
        terrain = TerrainResult(status="FAILED", message=f"Terrain could not be read ({type(exc).__name__}, "
                                                         f"diagnostic ID {diag_id}); the drillhole model is built "
                                                         "without it.")
        st.terrain_diag = d
    st.terrain_status = terrain.status
    _mark_terrain(step, terrain)
    release_memory()
    return terrain


def _terrain_notes(terrain: TerrainResult, ctx: dict[str, Any], st: "_RunState") -> None:
    """Repository hints, the DEM diagnosis and incomplete terrain stages of a terrain read."""
    terrain.repository = ctx.get("repository_report") or {}
    for rep in terrain.repository.get("repositories") or []:  # never reported as "no DEM found"
        if rep.get("status") == "NOT_ACCESSIBLE":
            terrain.hints.append(f"Central DEM repository {rep['index']} could not be read with this account "
                                 f"({rep.get('code')}): {rep.get('message') or ''}".strip())
        elif rep.get("status") == "SEARCH_INCOMPLETE":
            terrain.hints.append(f"Central DEM repository {rep['index']}: {rep['unlisted']} folder(s) not "
                                 "listed within the time budget (not treated as empty) - Retry terrain.")
    reps = terrain.repository.get("repositories") or []
    # "no match" only when every repository was searched completely - never for one not read
    if repository_urls() and ctx.get("repository_scanned") and reps and all(
            r.get("status") == "SEARCHED" for r in reps) and not any(
            r.get("matched") or r.get("spatial_candidates") for r in reps):
        names = ", ".join(p["name"] for p in terrain.repository.get("projects") or []) or "none recognised"
        terrain.hints.append(f"No DEM in the central repository matches this project (project names used: "
                             f"{names}).")
    terrain.dem_diagnosis = dem_diagnosis(terrain, len(repository_urls()), bool(ctx.get("repository_scanned")))
    st.terrain_phases = terrain.phases
    inc = ctx.setdefault("incomplete", [])
    if not ctx.get("terrain_listed") or "terrain_inspect" in terrain.incomplete:
        inc.append("D")
    if "terrain_dem" in terrain.incomplete:
        inc.append("E")
    if "terrain_ortho" in terrain.incomplete:
        inc.append("F")


def _mark_terrain(step: _Progress, terrain: TerrainResult) -> None:
    """v5.2: the DEM and orthophoto stages from the terrain's own statuses - never NOT_NEEDED for a stage that
    was blocked, never 'loaded' for an orthophoto that is not draped."""
    ts, msg = terrain.status, terrain.message or ""
    sts = terrain.statuses or {}
    if ts == "DISABLED":
        for k in ("dem", "ortho"):
            step.mark(k, "SKIPPED", "raster terrain is switched off on this server (NGM_RASTER_TERRAIN=0)")
        return
    if ts == "NOT_STARTED":
        for k in ("dem", "ortho"):
            step.mark(k, "BLOCKED", msg)
        return
    if ts in ("FAILED", "CANCELLED") and not sts:
        step.mark("dem", "FAILED", msg)
        step.mark("ortho", "BLOCKED", f"the terrain read failed: {msg}")
        return
    d, o, c = sts.get("dem") or {}, sts.get("ortho") or {}, sts.get("collar_elevation") or {}
    ds, os_ = d.get("status"), o.get("status")
    dinfo = {"file": d.get("file"), "status": ds, "terrain": ts, "collars_missing_z": c.get("missing"),
             "collars_recovered": c.get("recovered"), "collar_elevation": c.get("status")}
    dwhy = f"{ds}: {d.get('reason') or msg}"
    if ds == "LOADED":
        step.mark("dem", "PARTIAL" if ts == "PARTIAL" or c.get("status") in ("PARTIAL", "NOT_RECOVERED") else
                  "COMPLETED", "" if ts != "PARTIAL" and c.get("status") not in ("PARTIAL", "NOT_RECOVERED") else
                  (msg if ts == "PARTIAL" else f"collar elevations {c.get('status')}: {c.get('reason') or ''}"),
                  **dinfo)
    elif ds == "COLLARS_ONLY":
        step.mark("dem", "PARTIAL", f"the DEM is valid at the collars but its terrain was not read - {ts}: {msg}",
                  **dinfo)
    elif ds in ("NOT_FOUND", None):
        step.mark("dem", "SKIPPED", f"NOT_FOUND: {d.get('reason') or msg}", **dinfo)
    else:
        step.mark("dem", "FAILED" if d.get("first_failed") == "terrain_read" else "BLOCKED", dwhy, **dinfo)
    oinfo = {"file": o.get("file"), "status": os_}
    if os_ == "LOADED":
        step.mark("ortho", "COMPLETED", "", **oinfo)
    elif os_ == "AREA_NOT_SELECTED":
        step.mark("ortho", "PARTIAL", f"{os_}: {o.get('reason') or ''}", **oinfo)
    elif os_ in ("NOT_FOUND", None):
        step.mark("ortho", "SKIPPED", f"NOT_FOUND: {o.get('reason') or 'no RGB orthophoto was found'}", **oinfo)
    elif ds not in ("LOADED",) and os_ in ("OK", "FOUND"):
        step.mark("ortho", "BLOCKED", f"no terrain surface to drape it on - DEM {dwhy}", **oinfo)
    else:
        step.mark("ortho", "BLOCKED", f"{os_}: {o.get('reason') or ''}", **oinfo)


def _mark_geometry(step: _Progress, t: dict[str, Any], terrain: TerrainResult | None, ov: Overrides) -> None:
    """v5.2 stage 5: trajectories of the collars read so far (with DEM-derived elevations when the DEM gave
    them); the final model rebuilds them with every collar."""
    collars, surveys = t["collars"], t["surveys"]
    if not len(collars):
        step.mark("geometry", "BLOCKED", "no collar table read yet - the geometry is built with the collar sheets "
                                         "found in the pXRF workbooks", holes=0)
        return
    if terrain is not None:
        collars = _apply_dem_elevation(collars, terrain, [])
    dips = list(collars["Dip"].dropna()) + (list(surveys["Dip"].dropna()) if len(surveys) else [])
    convention, _ = detect_dip_convention(dips, ov.dip_convention)
    trajs, _ = build_trajectories(collars, surveys, convention)
    modes = [tr.coord_mode for tr in trajs.values()]
    info = {"holes": len(trajs), "absolute": modes.count("ABSOLUTE"), "relative": modes.count("RELATIVE"),
            "no_xy": modes.count("NONE"), "surveyed": sum(1 for tr in trajs.values() if tr.stations),
            "dem_derived_z": sum(1 for h in (terrain.filled if terrain is not None else {}) if h in trajs)}
    if info["absolute"] == info["holes"]:
        step.mark("geometry", "COMPLETED", "", **info)
    else:
        step.mark("geometry", "PARTIAL", f"{info['relative']} hole(s) without a collar elevation (relative depth "
                                         f"preview only), {info['no_xy']} without coordinates", **info)


def _mark_pxrf(step: _Progress, built: dict[str, Any], disc: DiscoveryResult) -> None:
    """v5.2 stage 6: readings read, placed along the trajectories, and files still waiting."""
    r, v = built["readings"], built["values"]
    stc = r["Validation_Status"].value_counts().to_dict() if len(r) else {}
    info = {"readings": int(len(r)), "placed": int(stc.get("VALID", 0)), "relative": int(stc.get("RELATIVE_ONLY", 0)),
            "excluded": int(stc.get("EXCLUDED", 0)), "elements": int(v["Element"].nunique()) if len(v) else 0,
            "files_waiting": int(disc.not_read)}
    if not len(r):
        step.mark("pxrf", "SKIPPED" if not disc.by_kind("pxrf") and not disc.not_read else "PARTIAL",
                  "no pXRF table in the selected data" if not disc.by_kind("pxrf") else
                  "no pXRF reading could be read from the pXRF tables", **info)
    elif disc.not_read:
        step.mark("pxrf", "PARTIAL", f"{disc.not_read} file(s) wait for the next batch (read automatically)", **info)
    elif not info["placed"]:
        step.mark("pxrf", "PARTIAL", "no reading could be placed in absolute 3D (see the drillhole audit)", **info)
    else:
        step.mark("pxrf", "COMPLETED", "", **info)


def _refresh_collars_geometry(step: _Progress, final: ModelResult) -> None:
    """v5.2: stages 2 and 5 marked early (before pXRF) are brought up to date with the final model - a collar CRS
    confirmed during the run, collar sheets found in the pXRF workbooks and DEM-derived collar elevations change
    them. A stage keeps PARTIAL with the final counts when the final model still lacks something."""
    s = final.summary or {}
    crs = (final.geo_context or {}).get("crs") or {}
    if step.stages.state("collars") == "PARTIAL" and crs.get("epsg") and crs.get("status") in CONFIRMED_CRS:
        step.mark("collars", "COMPLETED", "", crs_status=crs.get("status"), crs_epsg=crs.get("epsg"),
                  crs_confirmed_during_run=True)
    if step.stages.state("geometry") not in ("PARTIAL", "BLOCKED", "COMPLETED"):
        return
    rel, ab = s.get("holes_relative_only") or 0, s.get("holes_absolute_3d") or 0
    lit = s.get("lithology") or {}
    info = {"holes_absolute_3d": ab, "holes_relative_only": rel, "collars_dem_derived": s.get("collars_dem_derived"),
            "lithology_holes": lit.get("holes"), "lithology_intervals": lit.get("intervals")}
    if rel:
        step.mark("geometry", "PARTIAL", f"{rel} hole(s) without a collar elevation (relative depth preview only); "
                                         f"{ab} in absolute 3D", **info)
    elif ab:
        step.mark("geometry", "COMPLETED", "", **info)


def _mark_unified(step: _Progress, final: ModelResult) -> None:
    """v5.2 stage 7: the unified model - drillholes, pXRF, DEM terrain and orthophoto together."""
    s = final.summary or {}
    sts = s.get("statuses") or {}
    info = {"holes_absolute_3d": s.get("holes_absolute_3d"), "readings_valid": s.get("readings_valid"),
            "terrain": (sts.get("terrain") or {}).get("status"), "ortho": (sts.get("ortho") or {}).get("status")}
    if not final.ok:
        step.mark("unified", "FAILED", f"{final.error_code or final.status}", **info)
        return
    _refresh_collars_geometry(step, final)
    step.stages.info("geometry", holes_absolute_3d=s.get("holes_absolute_3d"), holes_relative_only=s.get("holes_relative_only"))
    label = s.get("run_label") or ""
    if (sts.get("terrain") or {}).get("status") == "PENDING":
        step.mark("unified", "PARTIAL", "drillhole model shown; the terrain is added next", **info)
    elif label.startswith("PARTIAL_SUCCESS —"):
        step.mark("unified", "PARTIAL", label + ((": " + (sts.get("unified") or {}).get("reason", "")) if
                                                 (sts.get("unified") or {}).get("reason") else ""), **info)
    else:
        step.mark("unified", "COMPLETED", "", **info)

def _terrain_roots(plan: Plan, listing: dict) -> list[dict]:
    seen: set[str] = set()
    out = []
    for t in list(plan.terrain) + [{"id": d["id"], "path": d["path"], "role": "terrain"}
                                   for d in listing.get("deferred") or []]:
        if t["id"] not in seen:
            seen.add(t["id"])
            out.append(t)
    out.sort(key=lambda t: (t.get("role") != "terrain", t["path"]))
    return out


def _area_holes(areas: dict | None, area: str | None) -> set[str] | None:
    if not area:
        return None
    holes = {h for h, (a, _) in (areas or {}).items() if a == area}
    return holes or None


def _terrain_stages(connector, tables, ctx, built, result, step: _Progress, st: _RunState, clock: StageClock,
                    diag_id: str, t0: float, area: str | None, retain: bool,
                    previous: TerrainResult | None = None,
                    reuse: tuple[ModelResult, dict[str, Any]] | None = None) -> ModelResult:
    """D-G. `reuse` (v5.0, area loads - `area_reuse`): (the session's model, its retained context); `tables`
    then holds the collar table only and the model is reused, not rebuilt (`_with_terrain`)."""
    incomplete: list[str] = ctx["incomplete"]
    if reuse is None and _apply_late_crs(tables, ctx):  # confirmed while the import was running
        ctx["crs_late"] = True
    frames = ctx.pop("packed_frames", None)
    if retain and frames is None and built is None:
        # v4.8: a rebuild (Continue / terrain): packed before the model is built - not on top of it
        frames = _pack_frames(tables) or False
        release_memory()
    try:
        if not config.raster_terrain():
            # v4.9: no raster is listed, inspected or read (Google Maps in the browser); a Continue / CRS rebuild
            # only rebuilds the drillhole model
            terrain = raster_terrain_disabled()
            st.skipped_stages = []
        elif not clock.can_start_terrain():
            incomplete += ["D", "E", "F", "G"]
            st.skipped_stages = ["D", "E", "F", "G"]
            terrain = previous or TerrainResult(
                status="NOT_STARTED", message="Terrain was not started: the job time limit was too close. Use "
                                              "'Retry terrain' - the drillhole model is kept.")
            if previous is not None:
                terrain.message = "Terrain was not retried: the job time limit was too close."
            if previous is not None and previous.status not in ("PENDING", "NOT_STARTED"):
                step.stages.wait("dem", terrain.message)
                step.stages.wait("ortho", terrain.message)
        else:
            # D: terrain discovery - terrain folders not listed yet (v5.2: normally listed with the project
            # discovery), rasters only, photo folders not paged
            clock.start("terrain_search")
            if not ctx.get("terrain_listed"):
                _list_terrain(connector, ctx, step, clock)
            _ensure_repository(connector, ctx, step, clock, tables["crs"])
            step.stages.hold("dem", "ortho")
            step("terrain_inspect")
            terrain = build_terrain(connector, ctx["terrain_files"], tables["collars"], tables["crs"],
                                    ctx["ov"].terrain_roles, progress=lambda d: step(step.stage or "terrain_inspect", d),
                                    cancelled=step.cancelled, area_holes=_area_holes(built["areas"] if built is not None
                                                                           else ctx.get("hole_areas"), area),
                                    phase=lambda name: step(name), deadline=clock.deadline_for,
                                    repository=ctx.get("repository"), dem_choice=ctx.get("dem_choice"))
            if previous is not None:
                terrain = _merge_terrain(previous, terrain)
            _terrain_notes(terrain, ctx, st)
        st.terrain_status = terrain.status
        _mark_terrain(step, terrain)
        # G: DEM samples / derived elevations change collars and audit reasons: recompute; otherwise
        # only the terrain state changes
        step("terrain_model")
        if reuse is not None and (terrain.samples != previous.samples or terrain.filled != previous.filled):
            # v5.0: this area load found DEM values at collars the model does not have yet (a raster inspected only
            # now): the drillhole model changes - rebuilt from the session's tables when memory allows it
            # (estimated like any rebuild), otherwise the model's elevations stay as they are and the user is told
            rows = context_rows(reuse[1])
            decision = admit(job_need_mb("terrain", rows), "terrain_job")
            if decision["ok"]:
                tables = _restore(reuse[1])[0]
                reuse = None
            else:
                new = sum(1 for h in terrain.filled if h not in previous.filled)
                terrain.samples, terrain.filled = previous.samples, previous.filled
                terrain.hints.append(
                    f"DEM values at collars changed in this step ({new} new DEM-derived collar elevation(s)) but the "
                    f"drillhole model was not rebuilt to keep the server within memory ({memory_refusal(decision)}) - "
                    "the model keeps its earlier elevations; use 'Retry terrain' to apply them.")
        if reuse is not None:
            # v5.0: the drillhole model is unchanged - reused as it is; only the terrain is new
            final = _with_terrain(reuse[0], ctx, terrain)
        elif built is None or terrain.filled or terrain.samples or ctx.get("crs_late"):
            # v4.8: the pre-terrain tables go before the model is rebuilt (never two full sets in memory);
            # a failure from here falls back to the published model or rebuilds without terrain
            built = None
            release_memory()
            final = _assemble(ctx, _finish(tables, terrain, ctx))
        else:
            final = _assemble(ctx, {**built, "terrain": terrain})
    except (ProcessingError, ReadLimit) as exc:  # cancellation / time limit
        if st.delivered is None and result is None:
            raise
        base = st.delivered or result
        cancelled = getattr(exc, "code", "") == "CANCELLED"
        st.terrain_status = "CANCELLED" if cancelled else "FAILED"
        step.stages.release("dem", "ortho")
        out = _terrain_stopped(base, "CANCELLED" if cancelled else "FAILED",
                               "Terrain was cancelled; the drillhole model is complete without it." if cancelled else
                               f"Terrain stopped ({getattr(exc, 'code', '')}); the drillhole model is shown "
                               "without it.")
        for k in ("dem", "ortho"):
            if step.stages.state(k) in ("PENDING", "RUNNING"):
                step.mark(k, "FAILED" if not cancelled else "BLOCKED", out.terrain_report.get("message") or "")
        _mark_unified(step, out)
        return out
    except Exception as exc:  # incl. MemoryError and Drive errors: terrain never removes the model
        gc.collect()
        if reuse is not None:
            # an area load onto the session's model: a failure leaves that model (and its terrain) as it is
            raise
        d = _diagnostic(diag_id, "memory" if isinstance(exc, MemoryError) else "internal", step, st, exc, t0)
        log.error("terrain stage failed diag=%s exception=%s location=%s", diag_id, type(exc).__name__,
                  " <- ".join(reversed(d["location"])) or "-")
        st.terrain_status = "FAILED"
        built = None
        release_memory()
        base = result if result is not None else _assemble(ctx, _finish(tables, TerrainResult(
            status="FAILED", message="Terrain could not be applied."), ctx))
        out = _terrain_stopped(base, "FAILED", f"Terrain could not be applied ({type(exc).__name__}, diagnostic "
                                               f"ID {diag_id}); the drillhole model is shown without it.", d)
        step.stages.release("dem", "ortho")
        for k in ("dem", "ortho"):
            if step.stages.state(k) in ("PENDING", "RUNNING"):
                step.mark(k, "FAILED", out.terrain_report.get("message") or "")
        _mark_unified(step, out)
        if retain and out.ok:
            out.retained = _retain(connector, tables, ctx, out, previous, frames)
        return out
    final.phase = "complete"
    _mark_unified(step, final)
    if retain and _retainable(final):
        final.retained = _retain(connector, tables, ctx, final, terrain, frames)
    return final


def _ensure_repository(connector, ctx: dict, step: _Progress, clock: StageClock, crs: dict | None) -> None:
    """The repository search before a terrain build. v5.4.2: the precheck search runs before the collar CRS is
    known; when it found no name match and left footprint candidates unchecked, it is repeated once the collar
    CRS is CONFIRMED, so candidates whose name states that EPSG are checked first (an order, never proof)."""
    if not repository_urls():
        return
    epsg = (crs or {}).get("epsg") if (crs or {}).get("status") in CONFIRMED_CRS else None
    if not ctx.get("repository_scanned"):
        _scan_dem_repositories(connector, ctx, step, clock, crs_epsg=epsg)
        return
    rep = ctx.get("repository_report") or {}
    if epsg and not rep.get("match_groups") and rep.get("crs_epsg") != epsg and any(
            r.get("footprint_candidates_not_checked") for r in rep.get("repositories") or []):
        _scan_dem_repositories(connector, ctx, step, clock, crs_epsg=epsg)


def _scan_dem_repositories(connector, ctx: dict, step: _Progress, clock: StageClock,
                           crs_epsg: int | None = None) -> None:
    """v4.6: the configured central DEM repositories, searched for this project's rasters (stage D)."""
    root = ctx["root"]
    try:
        ancestors = connector.folder_ancestors(root, int(config.system().get("terrain", {}).get(
            "project_name_parent_levels", 3)))
    except Exception:  # noqa: BLE001 - parent names are a hint only
        ancestors = []
    classes = ctx.get("file_classes") or {}
    tables = [f for f in ctx["files"] if not is_terrain_file(f) and classes.get(f.file_id, "actual") == "actual"]
    req = ctx.get("req")
    projects = project_names(root.name, ancestors, tables, typed=getattr(req, "project_name", None))
    step("terrain_search", "DEM repository")
    scan = scan_repositories(connector, projects, stop=clock.expired,
                             progress=lambda nf, nk: step("terrain_search", f"DEM repository · {nf} folders · {nk}"),
                             crs_epsg=crs_epsg)
    previous = set(ctx.get("repository_file_ids") or ())  # a repeated search replaces the earlier candidates
    kept = [f for f in ctx["terrain_files"] if f.file_id not in previous]
    seen = {f.file_id for f in kept}
    added = [f for f in scan.files if f.file_id not in seen]
    ctx["terrain_files"] = kept + added
    ctx["repository_file_ids"] = [f.file_id for f in added]
    ctx["repository"] = scan.info
    ctx["repository_report"] = scan.report
    ctx["repository_scanned"] = True


def _merge_terrain(prev: TerrainResult, new: TerrainResult) -> TerrainResult:
    """Terrain of another area added to what this session already loaded (patches of other areas
    kept; DEM samples and derived elevations from the latest verified inspection)."""
    by_id = {p["id"]: p for p in prev.patches}
    by_id.update({p["id"]: p for p in new.patches})
    new.patches = [by_id[k] for k in sorted(by_id, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0)]
    loaded = {p["id"] for p in new.patches}
    for g in new.groups:
        g["loaded"] = g["id"] in loaded
        g["selected"] = g["selected"] or g["id"] in loaded
    used = {r["file_id"]: r.get("used_for", []) for r in prev.rasters}
    for r in new.rasters:
        for u in used.get(r["file_id"], []):
            if u not in r.setdefault("used_for", []):
                r["used_for"].append(u)
    new.samples = {**prev.samples, **new.samples}
    new.filled = {**prev.filled, **new.filled}
    if new.patches:
        real = [p for p in new.patches if not p["flat"]]
        sel = [g for g in new.groups if g["selected"]]
        new.status = "FLAT_ONLY" if not real else "READY" if all(g["loaded"] for g in sel) else "PARTIAL"
        new.message = "; ".join(
            f"{p['id']}: " + (f"DEM {', '.join(p['dem'])}" if p["dem"] else "no DEM (flat preview)")
            + (f" + texture {', '.join(p['ortho'])}" if p["ortho"] else " (no orthophoto)") for p in new.patches)
    return new


def _terrain_stopped(result: ModelResult, status: str, message: str, diag: dict | None = None) -> ModelResult:
    """The drillhole model with a terrain stage that stopped (cancelled / failed)."""
    result.phase = "complete"
    result.terrain_report = {**(result.terrain_report or {}), "status": status, "message": message}
    result.terrain_gz = None
    result.summary["terrain_status"] = status
    if result.summary.get("run_status") == "COMPLETE_SUCCESS":
        result.summary["run_status"] = "PARTIAL_SUCCESS"
    result.summary["run_label"] = TERRAIN_UNAVAILABLE
    if isinstance(result.summary.get("statuses"), dict):  # v5.1
        result.summary["statuses"]["terrain"] = {"status": status, "reason": message}
        result.summary["statuses"]["unified"] = {"status": TERRAIN_UNAVAILABLE, "reason": message}
    disc = result.discovery
    for stp in disc.get("steps", []):
        if stp.get("key") in ("terrain", "dem", "ortho") and stp.get("state") == "pending":
            stp.update(state="warning", detail=message)
    disc["run_status"] = result.summary.get("run_status")
    if diag:
        result.diagnostic = {**result.diagnostic, "terrain": diag}
        disc["diagnostic"] = public_diagnostic(diag)
    result.message = result.message.replace(" Terrain (DEM / orthophoto) is being added.", "")
    if message and message not in result.message:
        result.message += " " + message
    return result


# ----------------------------------------------------------------------------- terrain retry context
# The normalised drillhole tables are kept for terrain retries in the session's memory, packed column
# by column: numeric columns as zlib-compressed arrays, other columns as compressed integer codes plus
# their distinct values (the original objects). Nothing is serialised to text or written anywhere.
def _pack_frame(df: pd.DataFrame) -> dict[str, Any]:
    cols = []
    for name in df.columns:
        col = df[name]
        dt = col.dtype
        if isinstance(dt, np.dtype) and dt.kind in "biufcmM":
            arr = np.ascontiguousarray(col.to_numpy())
            cols.append((name, "n", str(dt), zlib.compress(arr.tobytes(), 6), None))
        elif isinstance(dt, pd.CategoricalDtype):  # v4.8: codes + categories, no per-row object copy
            codes = np.ascontiguousarray(col.cat.codes.to_numpy())
            cols.append((name, "c", (str(codes.dtype), bool(dt.ordered)), zlib.compress(codes.tobytes(), 6),
                         list(dt.categories)))
        else:
            arr = col.to_numpy(dtype=object)
            isf = np.fromiter((type(x) is float for x in arr), dtype=bool, count=len(arr))
            if len(arr) >= 1000 and isf.sum() > len(arr) // 2:
                # v4.8: mostly numbers (Original_Value: the source's own cells) - a float array plus the
                # few other objects (text, integers, None) by code, instead of hashing every number
                rest = arr[~isf]
                codes, uniques = pd.factorize(rest)  # NaN is a float: the only missing value here is None (-1)
                cols.append((name, "m", dt, (zlib.compress(np.packbits(isf).tobytes(), 6),
                                             zlib.compress(arr[isf].astype("float64").tobytes(), 6),
                                             zlib.compress(np.ascontiguousarray(codes.astype(np.int32)).tobytes(), 6)),
                             list(uniques)))
                del rest, codes
                continue
            del isf
            codes, uniques = pd.factorize(col, use_na_sentinel=False)
            codes = np.ascontiguousarray(codes.astype(np.int32))
            cols.append((name, "o", dt, zlib.compress(codes.tobytes(), 6), list(uniques)))
    plain = isinstance(df.index, pd.RangeIndex) and df.index.start == 0 and df.index.step == 1
    index = None if plain else list(df.index)
    return {"n": len(df), "cols": cols, "index": index, "attrs": dict(df.attrs)}


def _unpack_frame(p: dict[str, Any]) -> pd.DataFrame:
    data = {}
    for name, kind, dt, blob, uniques in p["cols"]:
        if kind == "n":
            data[name] = np.frombuffer(zlib.decompress(blob), dtype=np.dtype(dt)).copy()
        elif kind == "c":
            codes = np.frombuffer(zlib.decompress(blob), dtype=np.dtype(dt[0])).copy()
            data[name] = pd.Categorical.from_codes(codes, categories=uniques, ordered=dt[1])
        elif kind == "m":
            n = int(p["n"])
            isf = np.unpackbits(np.frombuffer(zlib.decompress(blob[0]), dtype=np.uint8), count=n).astype(bool)
            vals = np.empty(n, dtype=object)
            vals[isf] = np.frombuffer(zlib.decompress(blob[1]), dtype=np.float64).tolist()
            u = np.empty(len(uniques) + 1, dtype=object)  # the last slot (code -1) is None
            u[:-1] = uniques
            codes = np.frombuffer(zlib.decompress(blob[2]), dtype=np.int32)
            if len(codes):
                vals[~isf] = u[codes]
            del u, isf, codes
            data[name] = vals
        else:
            codes = np.frombuffer(zlib.decompress(blob), dtype=np.int32)
            u = np.empty(len(uniques), dtype=object)
            u[:] = uniques
            vals = u[codes] if len(codes) else np.empty(0, dtype=object)
            del u
            data[name] = vals if dt == np.dtype(object) else pd.Series(vals, dtype=object).astype(dt)
    # v4.8: no consolidating copy of the columns just unpacked
    df = pd.DataFrame({c[0]: data.pop(c[0]) for c in p["cols"]}, copy=False)
    if len(df.columns) == 0:
        df = pd.DataFrame(index=range(p["n"]))
    if p["index"] is not None:
        df.index = p["index"]
    df.attrs.update(p.get("attrs") or {})
    return df


def _packed_size(p: dict[str, Any]) -> int:
    return sum((sum(map(len, c[3])) if isinstance(c[3], tuple) else len(c[3])) + 16 * len(c[4] or ())
               for c in p["cols"])


def _retainable(res: ModelResult) -> bool:
    """A model, or a run whose read stage stopped before any model existed (Continue processing)."""
    return res.ok or res.error_code == "READ_INCOMPLETE"


def _light_disc(disc: DiscoveryResult) -> DiscoveryResult:
    """The discovery result without table contents (headers and row counts only)."""
    out = DiscoveryResult(file_reports=disc.file_reports, content_sha256=dict(disc.content_sha256),
                          access_issues=list(disc.access_issues), not_read=disc.not_read)
    out.tables = [dataclasses.replace(t, frame=t.frame.iloc[:0].copy(),
                                      n_rows=t.n_rows if t.n_rows is not None else len(t.frame)) for t in disc.tables]
    return out


def _pack_frames(tables: dict) -> tuple[dict[str, Any], int] | None:
    """The normalised tables' DataFrames packed for the session; None when larger than
    server.terrain_context_max_mb or not packable."""
    limit = int(float(config.system().get("server", {}).get("terrain_context_max_mb", 48)) * 1048576)
    try:
        packed: dict[str, Any] = {}
        size = 0
        for k, v in tables.items():
            if isinstance(v, pd.DataFrame):
                packed[k] = ("frame", _pack_frame(v))
                size += _packed_size(packed[k][1])
                if size > limit:
                    log.warning("terrain context not kept: over %s MB", limit // 1048576)
                    return None
    except Exception as exc:  # a context that cannot be kept only disables the retry
        log.warning("terrain context not kept exception=%s", type(exc).__name__)
        return None
    return packed, size


def _retain(connector, tables: dict, ctx: dict, result: ModelResult,
            terrain: TerrainResult | None = None, frames: Any = None) -> dict[str, Any] | None:
    """Context for terrain_update: packed normalised tables (no raw grids), the listing and the
    terrain state. Session memory only; None when larger than server.terrain_context_max_mb.
    v4.8: `frames` = the frames packed earlier in this run (before the model was built, so packing
    never adds to the model's peak) or reused unchanged from the session (terrain retry); False = they
    could not be kept."""
    if frames is False:
        return None
    got = frames if frames is not None else _pack_frames(tables)
    if got is None:
        return None
    pf, size = got
    packed: dict[str, Any] = {}
    for k, v in tables.items():
        if isinstance(v, pd.DataFrame):
            if k not in pf:  # a frame not packed earlier (never expected): pack it now
                pf = {**pf, k: ("frame", _pack_frame(v))}
                size += _packed_size(pf[k][1])
            packed[k] = pf[k]
        else:
            packed[k] = ("value", v)
    for k, v in pf.items():  # v5.0: an area load restored the collar table only - the other frames stay packed
        packed.setdefault(k, v)
    keep = {k: v for k, v in ctx.items() if k not in ("filt", "ov", "disc", "crs_provider")}
    keep["disc"] = _light_disc(ctx["disc"])
    keep["terrain"] = terrain
    keep["rkeys"] = dict(getattr(connector, "_rkeys", {}) or {})
    size += 200 * (len(keep.get("other_paths") or []) + len(keep.get("files") or []))
    return {"tables": packed, "ctx": keep, "size": size, "areas": list(result.summary.get("areas") or [])}


def context_rows(retained: dict[str, Any] | None) -> int:
    """Value rows (pXRF + assay) of a session's packed tables: the size of a terrain / Continue rebuild."""
    if not retained:
        return 0
    n = 0
    for k in ("values", "assay_v"):
        kind, v = (retained.get("tables") or {}).get(k, (None, None))
        if kind == "frame" and isinstance(v, dict):
            n += int(v.get("n") or 0)
    return n


def _restore(retained: dict[str, Any], only: tuple[str, ...] | None = None) -> tuple[dict, dict]:
    """The session's tables unpacked (`only`: just these frames - the other values are always included)."""
    tables = {k: (_unpack_frame(v) if kind == "frame" else v) for k, (kind, v) in retained["tables"].items()
              if kind != "frame" or only is None or k in only}
    return tables, dict(retained["ctx"])


_CONTINUE_STATUSES = ("NOT_READ_TIME_BUDGET", "SKIPPED_MEMORY_BUDGET")


def files_waiting(retained: dict[str, Any] | None) -> int:
    """Selected table files of the session's model not read yet (time / memory budget)."""
    if not retained:
        return 0
    disc = (retained.get("ctx") or {}).get("disc")
    return sum(1 for r in (disc.file_reports if disc is not None else []) if r.get("status") in _CONTINUE_STATUSES)


def continue_update(connector: SourceConnector, retained: dict[str, Any], progress: ProgressFn | None = None,
                    cancelled: Callable[[], bool] | None = None, deadline: float | None = None,
                    crs_provider: Callable[[], dict[str, Any] | None] | None = None,
                    stages: RunStages | None = None) -> ModelResult:
    """Continue processing (v4.5): read the selected files a previous run did not reach (time or
    memory budget) and merge them into the session's model. Files already read are never read
    again; the normalised tables come from `retained` (session memory only). v5.0: the next batch of
    a one-click run; `crs_provider` = a collar CRS confirmed meanwhile (applied to this batch's model)."""
    return _run("continue", connector, progress, cancelled, deadline,
                lambda step, st, clock, diag_id, t0: _continue(connector, retained, step, st, diag_id, t0, clock,
                                                               crs_provider),
                stages)


def _merge_tables(old: dict[str, Any], new: dict[str, Any], filt) -> dict[str, Any]:
    """The session's normalised tables plus those of newly read files. Collars already in the model
    keep their record (a differing new record is flagged, never silently swapped)."""
    out = dict(old)
    issues = list(old["issues"])
    known = set(old["collars_all"]["Hole_ID"]) if len(old["collars_all"]) else set()
    nc = new["collars_all"]
    if len(nc):
        dup = dict(old["collars_all"].attrs.get("duplicates") or {})
        for h in sorted(set(nc["Hole_ID"]) & known):
            o = old["collars_all"].loc[old["collars_all"]["Hole_ID"] == h].iloc[0]
            n = nc.loc[nc["Hole_ID"] == h].iloc[0]
            diff = [c for c in ("Easting", "Northing", "Elevation") if pd.notna(o[c]) and pd.notna(n[c])
                    and abs(float(o[c]) - float(n[c])) > 0.01]
            d = dup.setdefault(h, {"records": 1, "files": 1, "spellings": [str(o["Hole_ID_Source"])], "conflict": []})
            d["records"] += 1
            d["conflict"] = sorted(set(d["conflict"]) | set(diff))
            if diff:
                issues.append(Issue("WARNING", "COLLAR_CONFLICT", f"a later file disagrees on {', '.join(diff)}; "
                                    f"keeping {o['Source_File_Name']} (read first)", hole_id=h))
        add = nc[~nc["Hole_ID"].isin(known)]
        ca = pd.concat([old["collars_all"], add], ignore_index=True)
        ca.attrs["duplicates"] = dup
        out["collars_all"] = ca
        add_f = add[add["Hole_ID"].map(filt)] if filt and len(add) else add
        out["collars"] = pd.concat([old["collars"], add_f], ignore_index=True)
    for k in ("surveys_all", "surveys", "readings", "values", "assay_r", "assay_v", "geology", "geotech"):
        if isinstance(new.get(k), pd.DataFrame) and len(new[k]):
            out[k] = concat_compact([old[k], new[k]]) if len(old[k]) else new[k]
    for k in ("surveys_all", "surveys"):
        if len(out[k]) and {"Hole_ID", "Depth_m"} <= set(out[k].columns):
            out[k] = out[k].drop_duplicates(["Hole_ID", "Depth_m"], keep="first").reset_index(drop=True)
    out["pxrf_holes_all"] = set(old["pxrf_holes_all"]) | set(new["pxrf_holes_all"])
    out["planned_ids"] = set(old["planned_ids"]) | set(new["planned_ids"])
    out["planned"] = old["planned"] + new["planned"]
    issues += [i for i in new["issues"] if i.code != "NO_COLLAR_TABLE" and not i.code.startswith("CRS_")]
    out["issues"] = issues
    out["failures"] = list(old["failures"]) + list(new["failures"])
    if old["crs"].get("status") in ("UNKNOWN", None) and new["crs"].get("status") not in ("UNKNOWN", None):
        out["crs"] = new["crs"]
    all_known = set(out["collars_all"]["Hole_ID"]) if len(out["collars_all"]) else set()
    out["parser"] = SampleIdParser(all_known)
    return out


def _continue(connector, retained: dict[str, Any], step: _Progress, st: _RunState, diag_id: str, t0: float,
              clock: StageClock, crs_provider: Callable[[], dict[str, Any] | None] | None = None) -> ModelResult:
    step("verify_access")
    tables, ctx = _restore(retained)
    ctx["crs_provider"] = crs_provider
    req: ProcessRequest = ctx["req"]
    ov, filt = Overrides.from_dict(req.mapping), _hole_filter(req.holes)
    ctx["ov"], ctx["filt"] = ov, filt
    previous = ctx.pop("terrain", None)
    rk = ctx.pop("rkeys", {}) or {}
    if hasattr(connector, "_rkeys"):
        connector._rkeys.update(rk)
    st.root, st.files, st.listing = ctx["root"], ctx["files"], ctx["listing"]
    st.terrain_roots = ctx.get("terrain_roots") or []
    old: DiscoveryResult = ctx["disc"]
    by_id = {f.file_id: f for f in ctx["files"]}
    todo = [by_id[r["file_id"]] for r in old.file_reports
            if r.get("status") in _CONTINUE_STATUSES and r["file_id"] in by_id]
    if not todo:
        raise ProcessingError("NOTHING_TO_CONTINUE", "Every selected file of this model was already read; nothing "
                                                     "is waiting.")
    planned_ids_files = set(ctx.get("planned_id_files") or ())

    def kind_for(sf: SourceFile, sheet: str | None) -> str | None:
        return "collar_planned" if sf.file_id in planned_ids_files else ov.kind_for(sf, sheet)

    def on_file(i: int, n: int, sf: SourceFile) -> None:
        st.item, st.files_read = sf.full_path, i - 1
        step("read_tables", f"{i}/{n}")
    step("read_tables", f"0/{len(todo)}")
    clock.start("read_tables")
    new_disc = discover(_collars_first(todo), connector.fetch, exclude=ov.is_excluded, column_map=ov.column_map_for,
                        kind_for=kind_for, on_file=on_file, stop=clock.expired, timer=st.read_timer)
    classes = ctx.get("file_classes") or {}
    for r in new_disc.file_reports:
        r.setdefault("dataset", classes.get(r["file_id"], ""))
    step("normalise")
    known = set(tables["collars_all"]["Hole_ID"]) if len(tables["collars_all"]) else set()
    with timed(st.read_timer, "normalisation"):
        new = _normalise_tables(new_disc, ctx["files"], ov, filt, connector, file_classes=classes, known_extra=known,
                                release=True)
        merged = _merge_tables(tables, new, filt)
    del tables  # v4.8: the restored value tables are replaced by the merged ones - not kept alongside
    done = {r["file_id"] for r in new_disc.file_reports}
    light = _light_disc(new_disc)
    reports = [r for r in old.file_reports if r["file_id"] not in done] + light.file_reports
    disc = DiscoveryResult(file_reports=reports, content_sha256={**old.content_sha256, **light.content_sha256},
                           access_issues=list(old.access_issues) + list(light.access_issues),
                           not_read=sum(1 for r in reports if r.get("status") == "NOT_READ_TIME_BUDGET"))
    disc.tables = list(old.tables) + list(light.tables)
    del new_disc, new
    release_memory()
    ctx["disc"], st.disc = disc, disc
    ctx["timer"] = st.read_timer
    ctx["continued"] = int(ctx.get("continued") or 0) + 1
    was = list(ctx.get("incomplete") or [])
    ctx["incomplete"] = [x for x in was if x == "A"] + (["B"] if disc.not_read else [])
    step("qaqc_xyz")
    new_collars = (set(merged["collars_all"]["Hole_ID"]) if len(merged["collars_all"]) else set()) - known
    # v5.0: a collar CRS confirmed during this batch: applied now, and the terrain is placed again with it
    crs_changed = _apply_late_crs(merged, ctx)
    if crs_changed:
        ctx["crs_late"] = True
    if (previous is not None and previous.status not in ("PENDING", "NOT_STARTED") and not new_collars
            and not crs_changed):
        # no new collar: the terrain already read for this model stays valid - not read again
        ctx["incomplete"] += [x for x in was if x in "DEFG"]
        frames = _pack_frames(merged) or False  # v4.8: before the model is built, not on top of it
        final = _assemble(ctx, _finish(merged, previous, ctx))
        final.phase = "complete"
        if _retainable(final):
            final.retained = _retain(connector, merged, ctx, final, previous, frames)
        return final
    # v4.8: built once, after terrain (no second full set of tables while terrain is read)
    return _terrain_stages(connector, merged, ctx, None, None, step, st, clock, diag_id, t0, None, True,
                           previous=previous)


def _terrain_retry(connector, retained: dict[str, Any], area: str | None, step: _Progress, st: _RunState, diag_id: str,
                   t0: float, clock: StageClock, crs: dict[str, Any] | None = None,
                   dem: str | None = None,
                   crs_provider: Callable[[], dict[str, Any] | None] | None = None,
                   model: ModelResult | None = None) -> ModelResult:
    step("verify_access")
    # v5.0: an area load onto the session's model needs the collar table only (the drillhole model is reused)
    light = area_reuse(retained, area, crs, dem, model)
    tables, ctx = _restore(retained, ("collars",) if light else None)
    ctx["crs_provider"] = crs_provider
    if light and _late_crs(tables, ctx) is not None:
        # a collar CRS confirmed meanwhile changes the drillhole model: a full rebuild, admitted on its own
        require(job_need_mb("terrain", context_rows(retained)), "terrain_job")
        light = False
        tables = _restore(retained)[0]
    # v4.8: the frames are restored and never changed by a terrain retry: the session's packed copy is
    # kept as it is (repacking would hold a second copy while the model is built)
    pf = {k: v for k, v in retained["tables"].items() if v[0] == "frame"}
    ctx["packed_frames"] = (pf, sum(_packed_size(v[1]) for v in pf.values()))
    req: ProcessRequest = ctx["req"]
    if crs and crs.get("epsg"):
        # the user confirmed the collar CRS: recorded in this session's request (never in Drive)
        req = _with_crs(req, crs)
        ctx["req"] = req
        tables["crs"] = detect_crs([], req.mapping["crs"])
    if dem:
        ctx["dem_choice"] = dem
    ctx["ov"] = Overrides.from_dict(req.mapping)
    ctx["filt"] = _hole_filter(req.holes)
    ctx["incomplete"] = [x for x in ctx.get("incomplete", []) if x in ("A", "B")]  # drillhole stages: as they were
    previous = ctx.pop("terrain", None)
    rk = ctx.pop("rkeys", {}) or {}
    if hasattr(connector, "_rkeys"):
        connector._rkeys.update(rk)
    st.root, st.files, st.listing = ctx["root"], ctx["files"], ctx["listing"]
    st.terrain_roots = ctx.get("terrain_roots") or []
    step("qaqc_xyz")
    # v4.8: the model is built once, after terrain (v4.7 also built it before terrain: two full sets of
    # tables in memory); only an area request without the stored area of each hole builds it first
    built = _finish(tables, TerrainResult(status="PENDING"), ctx) if area and not ctx.get("hole_areas") else None
    return _terrain_stages(connector, tables, ctx, built, None, step, st, clock, diag_id, t0, area, True,
                           previous=previous, reuse=(model, retained) if light else None)


# ----------------------------------------------------------------------------- performance report
def _stage_report(step: _Progress, st: "_RunState", result: ModelResult, failed_stage: str | None) -> list[dict]:
    """Per-stage performance (A-G): time, Drive requests, waits, folders, files, downloads, bytes,
    memory and status - counts only (no names, IDs or values)."""
    _, peak = memory_mb()
    listing, tl = st.listing or {}, {}
    if isinstance(result.discovery, dict):
        tl = result.discovery.get("terrain_listing") or {}
    s = result.summary or {}
    incomplete = set(s.get("incomplete_stages") or [])
    disc = st.disc
    out = []
    for key, name, steps in STAGE_GROUPS:
        ran = [x for x in steps if x in step.timings]
        m: dict[str, float] = {}
        for x in ran:
            for k, v in step.metrics.get(x, {}).items():
                m[k] = m.get(k, 0) + v
        seconds = round(sum(step.timings[x] for x in ran), 2)
        waits = (m.get("retry_wait_s") or 0) + (m.get("throttle_wait_s") or 0)
        rec: dict[str, Any] = {
            "key": key, "name": name, "seconds": seconds, "requests": int(m.get("requests") or 0),
            "retries": int(m.get("retries") or 0), "rate_limited": int(m.get("rate_limited") or 0),
            "backend_errors": int(m.get("backend_errors") or 0),
            "retry_wait_s": round(m.get("retry_wait_s") or 0, 2), "throttle_wait_s": round(m.get("throttle_wait_s") or 0, 2),
            "api_s": round(m.get("request_s") or 0, 2),
            "compute_s": round(max(0.0, seconds - (m.get("request_s") or 0) - waits), 2),
            "downloads": int(m.get("downloads") or 0), "bytes": int(m.get("bytes") or 0),
            "folders": None, "files": None, "peak_rss_mb": peak}
        if key == "A":
            rec["folders"], rec["files"] = listing.get("folders"), len(st.files)
        elif key == "B" and disc is not None:
            rec["files"] = sum(1 for r in disc.file_reports
                               if r.get("status") not in ("NOT_READ_TIME_BUDGET",) + _NOT_READ_BY_SELECTION)
            if st.read_timer:
                rec["breakdown_s"] = {k: round(v, 2) for k, v in st.read_timer.items()}
        elif key == "D":
            rec["folders"] = tl.get("folders")
            rec["files"] = tl.get("kept")
        if key in (getattr(st, "skipped_stages", None) or []):
            status = "SKIPPED_TIME_BUDGET"
        elif key in "EFG" and result.ok and getattr(st, "terrain_status", None) == "UNSUPPORTED_RUNTIME":
            status = "UNSUPPORTED_RUNTIME"  # D (the search) did its work; E-G could not read rasters
        elif key in "EF" and result.ok and getattr(st, "terrain_status", None) == "RESOURCE_LIMIT":
            status = "RESOURCE_LIMIT"  # no memory headroom for a terrain grid (exact numbers in the report)
        elif not ran and not (key in "DEFG" and result.ok):
            status = ("SKIPPED_TIME_BUDGET" if key in (getattr(st, "skipped_stages", None) or []) else "NOT_STARTED")
        elif failed_stage in steps and not result.ok:
            status = "CANCELLED" if result.error_code == "CANCELLED" else "FAILED"
        elif key in incomplete:
            status = "PARTIAL_TIME_BUDGET"
        elif key in "DEFG" and getattr(st, "terrain_status", None) in ("FAILED", "CANCELLED"):
            status = st.terrain_status
        else:
            # v5.1: a terrain stage is DONE, SKIPPED (with why), BLOCKED by an earlier failed check (with the
            # check) or FAILED after it ran - never a bare NOT_NEEDED
            why = _terrain_stage(key, bool(ran), result) if key in "DEFG" and result.ok else None
            status = why[0] if why else "DONE" if ran else "NOT_NEEDED"
            if why and why[1]:
                rec["reason"] = why[1]
        if key in "DEFG" and status in ("UNSUPPORTED_RUNTIME", "RESOURCE_LIMIT", "FAILED", "CANCELLED")                 and "reason" not in rec and result.terrain_report:
            rec["reason"] = result.terrain_report.get("message") or ""  # v5.1: the blocking reason, always shown
        rec["status"] = status
        out.append(rec)
    return out


def _terrain_stage(key: str, ran: bool, result: ModelResult) -> tuple[str, str] | None:
    """v5.1: (status, reason) of terrain stage D-G from the terrain's own statuses, or None = DONE."""
    tr = result.terrain_report or {}
    ts = tr.get("status") or ""
    if ts in ("", "PENDING", "NOT_STARTED"):
        return None if ran else ("NOT_STARTED", "")
    if ts == "DISABLED":
        return None if ran else ("SKIPPED", "raster terrain is switched off on this server")
    sts = tr.get("statuses") or {}
    if key == "D":
        return None if ran else ("SKIPPED", tr.get("message") or "")
    if key == "E":
        d = sts.get("dem") or {}
        if d.get("status") == "LOADED":
            return None
        if d.get("status") in ("NOT_FOUND", None):
            return ("SKIPPED", d.get("reason") or tr.get("message") or "no DEM/DTM/DSM raster was found")
        # FAILED only when a valid DEM could not be read for the terrain; otherwise an earlier check blocked it
        failed = ran and d.get("first_failed") == "terrain_read"
        return ("FAILED" if failed else "BLOCKED", f"{d.get('status')}: {d.get('reason') or tr.get('message') or ''}")
    if key == "F":
        o = sts.get("ortho") or {}
        if o.get("status") == "LOADED":
            return None
        if o.get("status") in ("AREA_NOT_SELECTED", "NOT_FOUND", None):
            return ("SKIPPED", (o.get("reason") or "no RGB orthophoto was found") if o else tr.get("message") or "")
        return ("FAILED" if ran else "BLOCKED", f"{o.get('status')}: {o.get('reason') or ''}")
    c = sts.get("collar_elevation") or {}
    if c.get("status") in ("RECOVERED", "NOT_NEEDED", None):
        return None if ran or c.get("status") is None else ("SKIPPED", "every collar has a measured elevation")
    if c.get("status") == "PARTIAL":
        return ("DONE", f"{c.get('recovered')} of {c.get('missing')} missing collar elevation(s) recovered; "
                        f"{c.get('reason') or ''}")
    dem_ok = (sts.get("dem") or {}).get("status") in ("LOADED", "COLLARS_ONLY", "FOUND")
    return ("FAILED" if ran and dem_ok else "BLOCKED", f"0 of {c.get('missing')} missing collar elevation(s) "
                                                       f"recovered: {c.get('reason') or ''}")


def _log_stages(kind: str, diag_id: str | None, perf: list[dict]) -> None:
    for p in perf:
        if p["status"] in ("NOT_STARTED", "NOT_NEEDED") and not p["seconds"]:
            continue
        log.info("stage diag=%s run=%s key=%s name=%s status=%s seconds=%s requests=%s retries=%s rate_limited=%s "
                 "backend_errors=%s retry_wait_s=%s throttle_wait_s=%s api_s=%s compute_s=%s folders=%s files=%s "
                 "downloads=%s mb=%s peak_mb=%s", diag_id or "-", kind, p["key"], p["name"], p["status"], p["seconds"],
                 p["requests"], p["retries"], p["rate_limited"], p["backend_errors"], p["retry_wait_s"],
                 p["throttle_wait_s"], p["api_s"], p["compute_s"], p["folders"] if p["folders"] is not None else "-",
                 p["files"] if p["files"] is not None else "-", p["downloads"], round(p["bytes"] / 1048576, 1),
                 p["peak_rss_mb"] if p["peak_rss_mb"] is not None else "-")
        if p.get("breakdown_s"):  # v4.5: where the read stage spends its time (seconds only)
            log.info("stage diag=%s run=%s key=%s breakdown %s", diag_id or "-", kind, p["key"],
                     " ".join(f"{k}={v}" for k, v in sorted(p["breakdown_s"].items())))


# table files this server could not hold (memory / size / cell budget): reported, never truncated
_LIMIT_STATUSES = ("SKIPPED_TABLE_LIMIT", "SKIPPED_SESSION_BUDGET", "SKIPPED_MEMORY_BUDGET", "LIMIT_EXCEEDED")


def _limited_files(disc: DiscoveryResult) -> list[dict]:
    return [r for r in disc.file_reports if r.get("limits") or r.get("status") in _LIMIT_STATUSES]


def _limits_step(limited: list[dict]) -> dict[str, Any]:
    files = []
    for r in limited[:200]:
        path = r.get("path") or ""
        folder, _, name = path.rpartition("/")
        fid = r.get("file_id") or ""
        files.append({"name": name or path, "path": folder, "file_id": None if "!" in fid else fid,
                      "status": r.get("status")})
    first = limited[0].get("limit") or ((limited[0].get("limits") or [{}])[0]).get("message") or ""
    return {"key": "limits", "state": "warning", "count": len(limited), "files": files,
            "detail": f"Not used - beyond this server's memory limits (each file's limitation is listed under "
                      f"Source files). First: {first}"}


def _assemble(ctx: dict[str, Any], built: dict[str, Any]) -> ModelResult:
    """Summary, schema report, browser payload, report and discovery checklist of one model."""
    root, req, files, disc, listing, filt = (ctx["root"], ctx["req"], ctx["files"], ctx["disc"], ctx["listing"],
                                             ctx["filt"])
    source = {"type": root.source_type, "id": root.id, "name": root.name, "kind": root.kind, "url": req.source_url}
    terrain: TerrainResult = built["terrain"]
    _label_patches(terrain, built["areas"])
    ctx["hole_areas"] = dict(built["areas"])  # v4.8: area of each hole (a later terrain retry for one area)
    summary = _summary(built, disc, files)
    summary.update(_terrain_summary(terrain, built))
    summary["folders_listed"] = listing.get("folders")
    summary["folders_skipped"] = listing.get("skipped_folders")
    summary["items_listed"] = listing.get("items")
    access = _access_issues(listing, disc, terrain, files, ctx["file_tiers"])
    summary.update(_access_summary(listing, access))
    summary["tables_not_processed"] = len(built.get("table_failures") or [])
    incomplete = sorted(set(ctx.get("incomplete") or []))
    summary["incomplete_stages"] = incomplete
    summary["files_not_read_time_budget"] = disc.not_read
    summary["folders_not_listed_time_budget"] = len(listing.get("unlisted_paths") or [])
    limited = _limited_files(disc)
    summary["files_over_limits"] = len(limited)
    schema = schema_report(disc, built)

    abs_areas = sorted({a for a, src in built["areas"].values() if src != "hole_prefix"})
    project_name = (req.project_name or _meaningful_name(root.name)
                    or (abs_areas[0] if len(abs_areas) == 1 else None) or root.name)
    processed_at = utcnow()
    meta = {"project_name": project_name, "source_name": root.name, "source_id": root.id,
            "source_type": root.source_type, "source_url": req.source_url,
            "hole_filter": ",".join(req.holes or []), "processed_at": processed_at,
            "engine_version": config.engine_version(), "visualization_template": TEMPLATE_ID,
            "crs": built["crs"], "dip_convention": built["dip_convention"],
            "synthetic": root.source_type == "memory_fixture", "terrain_status": terrain.status}

    placeable = summary["readings_valid"] + summary["readings_relative_only"]
    status, code = "MODEL_READY", None
    message = _model_sentence(summary)
    if filt and built["collar"].empty and summary["readings_total"] == 0:
        status, code = "NO_MODEL", "NO_HOLES_MATCH_FILTER"
        message = "No drillhole in the source matches the hole filter."
    elif placeable == 0 or summary["values_valid"] == 0:
        status = "NEEDS_MAPPING" if schema["needs_confirmation"] else "NO_MODEL"
        code = status
        message = "No 3D model could be built: " + "; ".join(_no_model_reasons(disc, built, summary)) + "."
        if disc.not_read:
            # the read stage stopped at its budget before the needed tables were read: not missing
            # data and not a schema question - Continue processing reads the rest (nothing twice)
            status, code = "NO_MODEL", "READ_INCOMPLETE"
            message = (f"No 3D model yet: {disc.not_read} selected file(s) were not read within the read-stage "
                       f"time budget (not treated as missing). Use Continue processing to read them - files "
                       f"already read are not read again.")
        elif status == "NEEDS_MAPPING":
            message += " Confirm the schema mapping to continue."
    run_status, message = _run_outcome(status, placeable, summary, access, limited, incomplete, disc, terrain,
                                       message)
    summary["run_status"] = run_status
    meta["status"] = ("validated" if summary["readings_valid"] > 0 else
                      "relative_only" if summary["readings_relative_only"] > 0 else "no_3d_model")

    base = {"collar": built["collar"], "survey": built["survey"], "pxrf_3d_coordinates": built["readings"],
            "pxrf_values": built["values"], "pxrf_duplicates": built["duplicates"], "traces": built["traces"],
            "pxrf_statistics": built["stats"], "completeness": built["completeness"], "audit": built["audit"],
            "geology": built["geology"], "geotech": built["geotech"],
            "lithology": built.get("lithology"), "lithology_report": built.get("lithology_report") or [],
            "assay_readings": built["assay_readings"], "assay_values": built["assay_values"]}
    payload = payload_gz = cfg = None
    if status == "MODEL_READY":
        with timed(ctx.get("timer"), "serialisation"):
            payload = build_payload(base, {k: meta[k] for k in ("project_name", "source_name", "source_id",
                                                                 "processed_at", "engine_version", "crs",
                                                                 "dip_convention", "status", "hole_filter",
                                                                 "synthetic", "terrain_status")})
            payload_gz = encode_payload(payload)
            cfg = build_model_config(payload, hashlib.sha256(payload_gz).hexdigest())

    readings = built["readings"]
    qaqc_report = {"summary": summary, "issues": [i.as_dict() for i in built["issues"]],
                   "unit_hints": built["unit_hints"], "dip_convention": built["dip_convention"], "crs": built["crs"],
                   "table_failures": built.get("table_failures") or [],
                   "exclusions_by_reason": (readings[readings["Exclusion_Reason"] != ""]["Exclusion_Reason"]
                                            .value_counts().to_dict() if len(readings) else {})}
    qaqc_report = json.loads(json.dumps(qaqc_report, default=str))
    manifest = {"source": source, "listed_at": processed_at, "fingerprint": ctx["source_fp"],
                "files": ctx["manifest_files"], "discovery": disc.file_reports}
    summary["peak_rss_mb"] = peak_rss_mb()
    summary["container_peak_mb"] = memory_now().get("container_peak_mb")  # v4.8 (None outside a container)
    try:
        report_md = render_report(meta, built, summary, disc)
    except Exception as exc:  # the written report is optional: never lose the model for it
        log.error("report rendering failed exception=%s location=%s", type(exc).__name__,
                  " <- ".join(reversed(code_location(exc))) or "-")
        report_md = f"The written report could not be rendered ({type(exc).__name__})."
    terrain_gz = encode_payload(terrain.payload()) if terrain.patches and status == "MODEL_READY" else None
    discovery = _discovery_checklist(root, listing, disc, built, summary, terrain, status, access, run_status)
    discovery["plan"] = ctx.get("plan") or {}
    discovery["terrain_listing"] = {k: v for k, v in (ctx.get("terrain_listing") or {}).items()
                                    if k not in ("access_issues", "deferred")}
    discovery["unlisted_paths"] = list(listing.get("unlisted_paths") or [])[:300]
    if ctx.get("plan"):
        pl = ctx["plan"]
        keys = [stp.get("key") for stp in discovery["steps"]]
        discovery["steps"].insert(keys.index("listing") + 1 if "listing" in keys else 1, {
            "key": "plan", "state": "done" if pl.get("drilling_folders") or pl.get("mode") != "targeted" else "missing",
            "count": len(pl.get("drilling_folders") or []),
            "detail": f"{pl.get('mode')}: drilling {', '.join(pl.get('drilling_folders') or []) or '-'}; terrain "
                      f"{', '.join(pl.get('terrain_folders') or []) or '-'}; "
                      f"{len(pl.get('other_topics') or [])} other-topic folder(s) not entered"})
    prov = ctx.get("provenance")
    if prov:
        discovery["provenance"] = prov
        keys = [stp.get("key") for stp in discovery["steps"]]
        n = prov.get("files_by_dataset") or {}
        other = {k: v for k, v in n.items() if k != "actual" and v}
        discovery["steps"].insert(keys.index("collar_files") if "collar_files" in keys else len(keys), {
            "key": "datasets", "state": "done" if n.get("actual") else "warning", "count": n.get("actual", 0),
            "detail": (f"actual field data{' ' + str(prov['latest_year']) if prov.get('latest_year') else ''}: "
                       f"{n.get('actual', 0)} table file(s) selected"
                       + (f"; not selected: {', '.join(f'{k} {v}' for k, v in other.items())}" if other else "")
                       + (f"; {len(prov.get('equivalent_exports') or [])} equivalent export(s) read once"
                          if prov.get("equivalent_exports") else ""))})
    if built.get("table_failures"):
        discovery["table_failures"] = built["table_failures"]
    if limited:
        keys = [stp.get("key") for stp in discovery["steps"]]
        discovery["steps"].insert(keys.index("access") + 1 if "access" in keys else len(keys), _limits_step(limited))
    return ModelResult(status=status, message=message, error_code=code, source=source, project_name=project_name,
                       processed_at=processed_at, summary=summary, qaqc_report=qaqc_report, manifest=manifest,
                       schema=schema, payload=payload, payload_gz=payload_gz, model_config=cfg, report_md=report_md,
                       audit=audit_records(built["audit"]), geo_context=_geo_context(built),
                       terrain_report=json.loads(json.dumps(terrain.report(), default=str)), terrain_gz=terrain_gz,
                       discovery=discovery, base_tables=base,
                       ip_seed={"root": ctx.get("root"), "folders": list(ctx.get("ip_folders") or []),
                                "files": list(ctx.get("ip_files") or []),
                                "mode": ctx.get("ip_mode") or (ctx.get("plan") or {}).get("mode")})


def _model_sentence(summary: dict[str, Any]) -> str:
    return (f"{summary['holes_discovered']} drillholes discovered: {summary['holes_absolute_3d']} in absolute 3D, "
            f"{summary['holes_relative_only']} in relative preview only, {summary['holes_excluded']} not drawn "
            f"(reasons in the drillhole inclusion audit); {summary['readings_valid']} pXRF readings placed in 3D "
            f"({len(summary['elements'])} elements/oxides).")


def _run_outcome(status: str, placeable: int, summary: dict[str, Any], access: list[dict], limited: list,
                 incomplete: list[str], disc: DiscoveryResult, terrain: TerrainResult,
                 message: str) -> tuple[str, str]:
    """Run status (COMPLETE_SUCCESS / PARTIAL_SUCCESS / FAILED) and the model message with what did not complete.
    v5.2: COMPLETE_SUCCESS only when every part is ready - drillholes, pXRF, the DEM terrain and the orthophoto
    texture; `summary["run_label"]` names what is missing (e.g. PARTIAL_SUCCESS — TERRAIN_READY,
    ORTHOPHOTO_UNAVAILABLE)."""
    problems = len(access) + summary["tables_not_processed"] + len(limited) + len(incomplete)
    run_status = ("FAILED" if status != "MODEL_READY" and not placeable else
                  "PARTIAL_SUCCESS" if problems else "COMPLETE_SUCCESS")
    if status == "MODEL_READY" and problems:
        essential = sum(1 for i in access if i.get("essential"))
        parts = []
        if access:
            parts.append(f"{len(access)} Google Drive item(s) could not be read"
                         + (f", {essential} of them in drilling/terrain folders" if essential else ""))
        if summary["tables_not_processed"]:
            parts.append(f"{summary['tables_not_processed']} table(s) could not be processed")
        if limited:
            parts.append(f"{len(limited)} table file(s) exceeded this server's memory limits and were not used")
        if incomplete:
            parts.append(f"stage(s) {', '.join(incomplete)} stopped at their time budget "
                         f"({summary['folders_not_listed_time_budget']} folder(s) not listed, "
                         f"{disc.not_read} file(s) not read"
                         + ("; 'Continue processing' reads them" if disc.not_read else "") + ")"
                         if set(incomplete) & {"A", "B"} else
                         "terrain was not started: the job time limit was too close (Retry terrain)"
                         if terrain.status == "NOT_STARTED" else
                         f"terrain stage(s) {', '.join(incomplete)} stopped at their time budget (Retry terrain)")
        message = "Partial success: " + "; ".join(parts) + " - see Discovery & Processing. " + message
    # v5.1: terrain that was looked for but could not be shown makes the run a partial success - stated as such
    unavailable = _terrain_unavailable(terrain) if status == "MODEL_READY" else None
    no_ortho = _ortho_unavailable(terrain) if status == "MODEL_READY" and not unavailable else None
    label = run_status
    if unavailable:
        if run_status == "COMPLETE_SUCCESS":
            run_status = "PARTIAL_SUCCESS"
        label = TERRAIN_UNAVAILABLE
        message = f"{TERRAIN_UNAVAILABLE}: {unavailable}. " + message
    elif no_ortho:
        if run_status == "COMPLETE_SUCCESS":
            run_status = "PARTIAL_SUCCESS"
        label = ORTHO_UNAVAILABLE
        message = f"{ORTHO_UNAVAILABLE}: {no_ortho}. " + message
    elif terrain.status in ("PENDING", "NOT_STARTED") and status == "MODEL_READY":
        if run_status == "COMPLETE_SUCCESS":
            run_status = "PARTIAL_SUCCESS"  # never complete before the terrain was read
        label = "PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_PENDING"
    elif run_status == "PARTIAL_SUCCESS":
        label = "PARTIAL_SUCCESS"
    if terrain.status == "PENDING" and status == "MODEL_READY":
        message += " Terrain (DEM / orthophoto) is being added."
    summary["run_label"] = label
    summary["run_status"] = run_status
    summary["statuses"] = _statuses(status, summary, terrain, unavailable, no_ortho)
    return run_status, message


TERRAIN_UNAVAILABLE = "PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE"
ORTHO_UNAVAILABLE = "PARTIAL_SUCCESS — TERRAIN_READY, ORTHOPHOTO_UNAVAILABLE"
RUN_LABELS = ("COMPLETE_SUCCESS", "PARTIAL_SUCCESS", TERRAIN_UNAVAILABLE, ORTHO_UNAVAILABLE,
              "PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_PENDING", "FAILED")
_TERRAIN_SHOWN = ("READY", "PARTIAL", "FLAT_ONLY")


def _ortho_unavailable(terrain: TerrainResult) -> str | None:
    """v5.2: why the DEM terrain shown has no orthophoto texture (None when the orthophoto is draped). Never
    replaced by a geological map or a generated image: the terrain keeps its elevation colours."""
    if terrain.status not in ("READY", "PARTIAL"):
        return None
    o = (terrain.statuses or {}).get("ortho") or {}
    st = o.get("status")
    if st == "LOADED":
        return None
    if st in ("NOT_FOUND", None):
        return "no RGB orthophoto raster was found in the project folders"
    return f"{st}" + (f" - {o['file']}" if o.get("file") else "") + (f": {o['reason']}" if o.get("reason") else "")


def _terrain_unavailable(terrain: TerrainResult) -> str | None:
    """Why the terrain that was looked for is not shown (None: shown, not attempted yet, switched off, or the
    project has no terrain raster anywhere and no DEM repository is configured)."""
    d = (terrain.statuses or {}).get("dem") or {}
    if terrain.status == "FLAT_ONLY" and d.get("file") and d.get("status") not in ("LOADED", None):
        # an orthophoto drawn flat is a preview: the DEM that was found could not give it elevations
        return f"flat orthophoto preview only - DEM {d['status']} - {d['file']}: {d.get('reason') or ''}".strip()
    if terrain.status == "FLAT_ONLY":  # v5.2: a flat preview is never the DEM terrain
        return f"flat orthophoto preview only - no DEM: {d.get('reason') or 'no DEM/DTM/DSM raster was found'}"
    if terrain.status in _TERRAIN_SHOWN + ("PENDING", "NOT_STARTED"):
        return None
    if terrain.status in ("FAILED", "CANCELLED"):
        return terrain.message or terrain.status
    if terrain.status == "DISABLED":  # v5.2: the complete model includes the terrain - stated, never hidden
        return "raster terrain is switched off on this server (NGM_RASTER_TERRAIN=0)"
    repos = (terrain.repository or {}).get("repositories") or []
    if not terrain.rasters and not repos:
        return ("no DEM/DTM/DSM or orthophoto raster was found in the project folders"
                + ("" if repository_urls() else " and no central DEM repository is configured"))
    if d.get("status") == "COLLARS_ONLY" and d.get("file"):  # valid DEM: the terrain read itself is the reason
        return (f"DEM {d['file']} is valid at the collars, but its terrain was not read - {terrain.status}: "
                f"{terrain.message or ''}").strip()
    if d.get("file") and d.get("status") not in ("LOADED", None):
        return f"DEM {d['status']} - {d['file']}: {d.get('reason') or ''}".strip()
    return terrain.message or terrain.status


def _statuses(status: str, summary: dict[str, Any], terrain: TerrainResult, unavailable: str | None,
              no_ortho: str | None = None) -> dict:
    """v5.1 separate statuses: drillholes / pXRF, DEM, orthophoto, collar elevation recovery, unified 3D.
    v5.2 adds pXRF and the downhole assay graph (bars need readings placed along trajectories)."""
    ts = terrain.statuses or {}
    ready = status == "MODEL_READY"
    placed = int(summary.get("readings_valid") or 0)
    n_el = len(summary.get("elements") or [])
    unified = (TERRAIN_UNAVAILABLE if ready and unavailable else
               "MODEL_READY_WITH_TERRAIN" if ready and terrain.status in _TERRAIN_SHOWN else
               "DRILLHOLES_READY, TERRAIN_PENDING" if ready and terrain.status in ("PENDING", "NOT_STARTED") else
               "DRILLHOLES_READY" if ready else status)
    return {"drillholes": {"status": "DRILLHOLES_READY" if ready else status,
                           "holes_absolute_3d": summary.get("holes_absolute_3d"),
                           "holes_relative_only": summary.get("holes_relative_only"),
                           "readings_valid": summary.get("readings_valid")},
            "dem": ts.get("dem") or {"status": terrain.status}, "ortho": ts.get("ortho") or {"status": terrain.status},
            "collar_elevation": ts.get("collar_elevation") or {"status": "NOT_CHECKED"},
            "terrain": {"status": terrain.status, "reason": terrain.message},
            "pxrf": {"status": ("PXRF_READY" if ready and placed else "NO_PLACED_READINGS" if ready else status),
                     "readings_total": summary.get("readings_total"), "readings_valid": placed, "elements": n_el,
                     "files_waiting": summary.get("files_not_read_time_budget")},
            "assay_graph": {"status": ("ASSAY_GRAPH_READY" if ready and placed and n_el else
                                       "NO_PLACED_READINGS" if ready else status),
                            "readings": placed, "elements": n_el,
                            "reason": "" if placed else "no pXRF reading is placed along a trajectory in absolute 3D"},
            "lithology": summary.get("lithology") or {"status": "NOT_FOUND", "holes": 0, "intervals": 0},
            "unified": {"status": unified, "reason": unavailable or no_ortho or "",
                        "texture": "ORTHOPHOTO" if terrain.status in ("READY", "PARTIAL") and not no_ortho else
                                   "ELEVATION_COLOURS" if terrain.status in ("READY", "PARTIAL") else None},
            "run": {"status": summary.get("run_status"), "label": summary.get("run_label")}}


# the discovery steps that describe the terrain (and the access check, which includes raster reads)
_TERRAIN_STEPS = ("access", "dem", "ortho", "terrain")


def _with_terrain(prev: ModelResult, ctx: dict[str, Any], terrain: TerrainResult) -> ModelResult:
    """v5.0: the session's model with the terrain of another exploration area added. The drillhole model is
    unchanged (same collars, collar CRS and DEM elevations), so its tables are neither restored nor rebuilt
    (a 512 MB instance could not hold them again next to the loaded model): only the terrain, the terrain
    parts of the summary, discovery checklist and report, and the run status are new."""
    _label_patches(terrain, ctx["hole_areas"])
    listing, disc = ctx["listing"], ctx["disc"]
    summary = {k: v for k, v in prev.summary.items() if k != "stages"}
    summary.update(_terrain_fields(terrain))
    access = _access_issues(listing, disc, terrain, ctx["files"], ctx["file_tiers"])
    summary.update(_access_summary(listing, access))
    incomplete = sorted(set(ctx.get("incomplete") or []))
    summary["incomplete_stages"] = incomplete
    limited = _limited_files(disc)
    run_status, message = _run_outcome("MODEL_READY", 1, summary, access, limited, incomplete, disc, terrain,
                                       _model_sentence(summary))
    summary["run_status"] = run_status
    summary["peak_rss_mb"] = peak_rss_mb()
    summary["container_peak_mb"] = memory_now().get("container_peak_mb")
    fresh = _discovery_checklist(ctx["root"], listing, disc, {"crs": prev.geo_context.get("crs") or {}}, summary,
                                 terrain, "MODEL_READY", access, run_status)
    by_key = {x["key"]: x for x in fresh["steps"] if x["key"] in _TERRAIN_STEPS}
    discovery = {**prev.discovery, "steps": [by_key.get(x.get("key"), x) for x in prev.discovery.get("steps") or []],
                 "access_issues": fresh["access_issues"], "run_status": run_status,
                 "terrain_listing": {k: v for k, v in (ctx.get("terrain_listing") or {}).items()
                                     if k not in ("access_issues", "deferred")}}
    discovery.pop("stages", None)
    qaqc = {**prev.qaqc_report, "summary": json.loads(json.dumps(summary, default=str))}
    return dataclasses.replace(
        prev, message=message, summary=summary, qaqc_report=qaqc, discovery=discovery,
        report_md=refresh_terrain_report(prev.report_md, summary, terrain),
        terrain_report=json.loads(json.dumps(terrain.report(), default=str)),
        terrain_gz=encode_payload(terrain.payload()) if terrain.patches else None,
        timings={}, diagnostic={}, phase="complete", retained=None, base_tables={}, payload=None)


def _label_patches(terrain: TerrainResult, areas: dict[str, tuple[str, str]]) -> None:
    for p in list(terrain.patches) + list(terrain.groups):
        names = [areas.get(h, ("", ""))[0] for h in p["holes"]]
        names = [n for n in names if n]
        p["label"] = max(sorted(set(names)), key=names.count) if names else p["id"]
        p["areas"] = sorted(set(names))


def _terrain_fields(terrain: TerrainResult) -> dict[str, Any]:
    """The summary fields of the terrain alone (no drillhole table needed)."""
    used = lambda what: sorted({r["name"] for r in terrain.rasters if what in r.get("used_for", [])})  # noqa: E731
    return {"terrain_status": terrain.status,
            "terrain_rasters_found": len(terrain.rasters),
            "terrain_dem_used": used("terrain geometry"), "terrain_texture_used": used("terrain texture"),
            "terrain_patches": len(terrain.patches),
            "terrain_read_mb": round(terrain.bytes_read / 1048576, 1)}


def _terrain_summary(terrain: TerrainResult, built: dict) -> dict[str, Any]:
    c = built["collar"]
    return {**_terrain_fields(terrain),
            "collars_dem_derived": int((c["Elevation_Source"] == "DEM_DERIVED").sum()) if len(c) else 0,
            "collars_measured_elevation": int((c["Elevation_Source"] == "SURVEY_MEASURED").sum()) if len(c) else 0}


def peak_rss_mb() -> float | None:
    """Peak resident memory of this process (Linux / cloud host); None where unavailable."""
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        return None
    return None


def _access_issues(listing: dict, disc: DiscoveryResult, terrain: TerrainResult, files: list[SourceFile],
                   file_tiers: dict[str, int]) -> list[dict]:
    """Every Google Drive item this run could not read - folders and shortcuts (listing), files
    (table download) and rasters (ranged reads) - each with its actual HTTP status, Google
    reason, operation, retries and a resolution. Shown to the signed-in user only; never logged."""
    by_id = {f.file_id: f for f in files}

    def essential(fid) -> bool:
        sf = by_id.get(fid)
        return bool(sf is not None and (file_tiers.get(fid, 1) == TIER_PRIORITY or relevant_file(sf)))

    out = [dict(i) for i in listing.get("access_issues", [])]
    for i in disc.access_issues:
        out.append({**i, "essential": essential(i.get("id"))})
    for r in terrain.rasters:
        if r.get("status") == "ACCESS_ERROR" and isinstance(r.get("access"), dict):
            d = dict(r["access"])
            d.setdefault("resolution", RESOLUTION.get(d.get("code", ""), ""))
            d.update(kind="file", id=r.get("file_id"), name=r.get("name"),
                     path="/".join(p for p in (r.get("path"), r.get("name")) if p),
                     link=drive_link(r.get("file_id"), False), final_status="SKIPPED", essential=True)
            out.append(d)
    keys = ("kind", "id", "name", "path", "link", "operation", "http_status", "reason", "category", "code",
            "google_message", "retries", "final_status", "essential", "resolution", "message", "modes_tried",
            "shortcut_id", "request", "circuit_open", "stage")
    return [{k: scrub_secrets(v) if isinstance(v, str) else v for k, v in i.items() if k in keys} for i in out]


def _access_summary(listing: dict, access: list[dict]) -> dict[str, Any]:
    by_cat: dict[str, int] = {}
    for i in access:
        by_cat[i.get("category") or "other"] = by_cat.get(i.get("category") or "other", 0) + 1
    req = listing.get("requests") or {}
    return {"access_issues": len(access), "access_issues_essential": sum(1 for i in access if i.get("essential")),
            "access_issues_by_category": by_cat, "listing_mode": listing.get("listing_mode"),
            "folders_by_tier": listing.get("folders_by_tier"), "files_not_relevant": listing.get("not_relevant", 0),
            "duplicate_files_skipped": listing.get("duplicates", 0), "drive_requests": req.get("requests"),
            "drive_retries": req.get("retries"), "drive_rate_limited": req.get("rate_limited"),
            "drive_backend_errors": req.get("backend_errors"), "drive_fallbacks": req.get("fallbacks"),
            "drive_strategies_disabled": listing.get("strategies_disabled") or [],
            "drive_circuit_open": bool(listing.get("circuit_open")),
            "folders_not_listed": listing.get("folders_not_listed", 0), "media_skipped": listing.get("media_skipped", 0)}


def _discovery_checklist(root, listing: dict, disc: DiscoveryResult, built: dict, summary: dict,
                         terrain: TerrainResult, status: str, access: list[dict] | None = None,
                         run_status: str = "COMPLETE_SUCCESS") -> dict[str, Any]:
    """What the run actually found, step by step (shown in the discovery panel). A step is
    'done' only when it completed; missing or incompatible data is stated explicitly."""
    def files_of(kind):
        seen, out = set(), []
        for t in disc.by_kind(kind):
            if t.source.file_id not in seen:
                seen.add(t.source.file_id)
                out.append({"name": t.source.name, "path": t.source.path, "file_id": t.source.file_id})
        return out
    rasters = terrain.rasters
    pending = terrain.status in ("PENDING", "NOT_STARTED")  # not searched yet: never "not found"
    search_cut = "D" in (summary.get("incomplete_stages") or [])  # terrain search stopped: absence unproven

    def rasters_with(roles):
        return [{"name": r["name"], "path": r["path"], "file_id": r["file_id"], "status": r["status"],
                 "outcome": raster_outcome(r), "used": bool(r.get("used_for"))}
                for r in rasters if raster_role(r) in roles]

    def outcome(roles):  # never "not found" while raster support is unavailable or the search is unfinished
        return category_outcome([r for r in rasters if raster_role(r) in roles], searched=not pending,
                                search_complete=not search_cut)
    crs = built["crs"]
    a = summary
    steps = [
        {"key": "project", "state": "done", "count": None, "detail": root.name},
        {"key": "listing", "state": "done", "count": listing.get("kept"),
         "detail": f"{listing.get('folders', 0)} folders, {listing.get('items', 0)} items listed, "
                   f"{listing.get('skipped_folders', 0)} non-geological folders skipped, "
                   f"{listing.get('not_relevant', 0)} files in other acquisition folders not relevant, "
                   f"{listing.get('duplicates', 0)} identical copies read once"},
        {"key": "access", "state": "done" if not access else "warning",
         "count": len(access or []),
         "detail": (f"{len(access)} item(s) could not be read, "
                    f"{sum(1 for i in access if i.get('essential'))} in drilling/terrain folders"
                    if access else "every listed folder and file was readable")},
        {"key": "collar_files", "state": "done" if disc.by_kind("collar") else "missing",
         "count": len(files_of("collar")), "files": files_of("collar")},
        {"key": "pxrf_files", "state": "done" if disc.by_kind("pxrf") else "missing",
         "count": len(files_of("pxrf")), "files": files_of("pxrf")},
        {"key": "survey_files", "state": "done" if disc.by_kind("survey") else "missing",
         "count": len(files_of("survey")), "files": files_of("survey")},
        {"key": "dem", "state": "pending" if pending else "done" if a.get("terrain_dem_used") else "warning"
         if rasters_with(("dem", "dsm")) or search_cut else "missing", "count": len(rasters_with(("dem", "dsm"))),
         "files": rasters_with(("dem", "dsm")), "outcome": outcome(("dem", "dsm"))},
        {"key": "ortho", "state": "pending" if pending else "done" if a.get("terrain_texture_used") else "warning"
         if rasters_with(("ortho",)) or search_cut else "missing", "count": len(rasters_with(("ortho",))),
         "files": rasters_with(("ortho",)), "outcome": outcome(("ortho",))},
        {"key": "crs", "state": "done" if crs.get("status") in ("STATED_IN_SOURCE", "CONFIRMED_BY_USER") else "warning",
         "count": None, "detail": f"{crs.get('status')} {('EPSG:' + str(crs['epsg'])) if crs.get('epsg') else ''}".strip()},
        {"key": "terrain", "state": "pending" if terrain.status == "PENDING" else "done" if terrain.status == "READY" else "warning"
         if terrain.status in ("PARTIAL", "FLAT_ONLY", "NOT_ALIGNED", "FAILED", "NOT_STARTED", "UNSUPPORTED_RUNTIME",
                               "RESOURCE_LIMIT")
         or search_cut
         else "missing",
         "count": len(terrain.patches),
         "detail": terrain.message},
        {"key": "holes", "state": "done" if a.get("holes_absolute_3d") else "warning",
         "count": a.get("holes_absolute_3d"),
         "detail": f"{a.get('holes_discovered', 0)} discovered, {a.get('holes_absolute_3d', 0)} absolute 3D, "
                   f"{a.get('holes_relative_only', 0)} relative only, {a.get('holes_excluded', 0)} not drawn, "
                   f"{a.get('collars_dem_derived', 0)} DEM-derived elevations"},
        {"key": "model", "state": "done" if status == "MODEL_READY" else "missing", "count": None, "detail": status},
    ]
    if terrain.status == "DISABLED":  # v4.9: rasters are not part of the workflow - never "missing"
        steps = [x for x in steps if x["key"] not in ("dem", "ortho", "terrain")]
        keys = [x["key"] for x in steps]
        steps.insert(keys.index("holes") if "holes" in keys else len(steps), {
            "key": "map", "state": "done" if crs.get("epsg") else "warning", "count": None,
            "detail": ("Google Maps (browser): collars placed from " + f"EPSG:{crs['epsg']}" if crs.get("epsg") else
                       "Google Maps (browser): the collar CRS is needed to place the drillholes on the map - "
                       "confirm the EPSG code") + "; project DEM / orthophoto files are not read"})
    listing = {k: v for k, v in listing.items() if k not in ("access_issues", "file_tiers", "paths")}
    return {"source_type": root.source_type, "steps": steps, "listing": listing, "access_issues": access or [],
            "run_status": run_status}


def _geo_context(built: dict) -> dict[str, Any]:
    """What terrain alignment needs: the collar CRS (as detected - never guessed) and collar
    positions of the holes the audit lists."""
    a = built["audit"]
    holes = []
    for _, r in a.iterrows() if len(a) else []:
        if r["Easting"] is not None and r["Northing"] is not None and pd.notna(r["Easting"]) and pd.notna(r["Northing"]):
            z = r["Elevation"] if r["Elevation"] is not None and pd.notna(r["Elevation"]) else None
            mode = "abs" if r["Included_Absolute_3D"] else "rel" if r["Relative_Preview_Only"] else "none"
            zsrc = r.get("Elevation_Source") if hasattr(r, "get") else None
            holes.append({"id": r["Hole_ID"], "e": float(r["Easting"]), "n": float(r["Northing"]),
                          "z": float(z) if z is not None else None, "mode": mode,
                          "zsrc": zsrc if isinstance(zsrc, str) else None})
    return {"crs": built["crs"], "holes": holes, "traces": _trace_xy(built.get("traces"))}


def _trace_xy(traces: pd.DataFrame | None) -> dict[str, list[list[float]]]:
    """v4.9: the plan projection of each drillhole trace (easting / northing, decimated) for the browser map -
    a surface projection, never an underground position."""
    if traces is None or not len(traces) or not {"Hole_ID", "Easting", "Northing"} <= set(traces.columns):
        return {}
    limit = int(config.maps_settings({}).get("trace_points_per_hole") or 60)
    t = traces[traces["Easting"].notna() & traces["Northing"].notna()]
    if "Depth_m" in t.columns:
        t = t.sort_values(["Hole_ID", "Depth_m"])
    out: dict[str, list[list[float]]] = {}
    for hid, g in t.groupby("Hole_ID", sort=False):
        pts = [[round(float(e), 2), round(float(n), 2)] for e, n in zip(g["Easting"], g["Northing"])]
        out[str(hid)] = decimate(pts, limit)
    return out


def _no_model_reasons(disc: DiscoveryResult, built: dict, summary: dict) -> list[str]:
    reasons = []
    if not disc.by_kind("collar"):
        reasons.append("no collar table was recognised")
    elif built["collar"][["Easting", "Northing"]].dropna().empty:
        reasons.append("no collar has valid coordinates")
    if not disc.by_kind("pxrf"):
        reasons.append("no pXRF table was recognised")
    elif summary["readings_total"] and summary["readings_valid"] + summary["readings_relative_only"] == 0:
        reasons.append("no pXRF reading could be matched to a collar with a usable depth")
    if summary["readings_total"] and summary["values_valid"] == 0:
        reasons.append("no concentration has a confirmed unit")
    return reasons or ["no usable pXRF measurement was found"]


# ----------------------------------------------------------------------------- normalise
# Errors that must stop the run (cancellation, memory, fatal Drive access) - never isolated per table.
_FATAL = (ProcessingError, ReadLimit, MemoryError, SourceAccessError)


def _per_table(fn: Callable, tables: list, failures: list[dict], issues: list[Issue], *args, **kw):
    """Run a normaliser over all tables of one kind; if it raises, find the table(s) that cause
    it, report them (TABLE_NOT_PROCESSED, file shown to the signed-in user only) and use the
    others - one malformed table never removes the whole model."""
    try:
        return fn(tables, *args, **kw)
    except _FATAL:
        raise
    except Exception as exc:
        if not tables:
            raise
        first = exc
    good = []
    for t in tables:
        try:
            fn([t], *args, **kw)
            good.append(t)
        except _FATAL:
            raise
        except Exception as exc:
            failures.append({"kind": getattr(t, "kind", None), "file": t.source.full_path, "sheet": t.sheet,
                             "file_id": t.source.file_id, "exception_type": type(exc).__name__})
            log.error("table not processed normaliser=%s exception=%s location=%s", getattr(fn, "__name__", "?"),
                      type(exc).__name__, " <- ".join(reversed(code_location(exc))) or "-")
    if len(good) == len(tables):  # no single table fails alone: the combination does - a defect
        raise first
    issues.append(Issue("ERROR", "TABLE_NOT_PROCESSED", "Table(s) that could not be processed were left out "
                        "(listed in Discovery & Processing); the other tables were used",
                        count=len(tables) - len(good)))
    return fn(good, *args, **kw)


def _release_frames(tables: list) -> None:
    """v4.8: the raw cells of tables already normalised are not kept for the rest of the run (header and
    row count stay for the schema report); collar and survey tables keep theirs (CRS evidence)."""
    for t in tables:
        if t.n_rows is None:
            t.n_rows = len(t.frame)
        t.frame = t.frame.iloc[:0].copy()


def _tag_collar_sources(tables: list) -> None:
    """Collar source priority (v4.5): an authoritative collar REGISTER (one table for several holes,
    not inside a hole folder) before measured collar SURVEY files (per hole / collar-survey folder),
    before other collar tables. normalize_collars resolves conflicts in this order."""
    for t in tables:
        t.notes = [n for n in t.notes if n not in ("collar_register", "collar_survey")]
        col = t.std_col("Hole_ID")
        n_holes = t.frame[col].map(canon_hole_id).dropna().nunique() if col and len(t.frame) else 0
        segs = [p for p in t.source.path.split("/") if p]
        in_hole_folder = any(_GENERIC_HOLE_RE.fullmatch(re.sub(r"^\s*\d{1,3}\s*[.)_\-]\s*", "", s).strip())
                             for s in segs)
        survey_folder = any(re.search(r"collar\s*survey|site\s*setup|survey", s, re.I) for s in segs[-2:])
        if n_holes >= 2 and not in_hole_folder and not survey_folder:
            t.notes.append("collar_register")
        elif in_hole_folder or survey_folder:
            t.notes.append("collar_survey")


def _normalise_tables(disc: DiscoveryResult, files: list[SourceFile], ov: Overrides, filt,
                      connector: SourceConnector, file_classes: dict[str, str] | None = None,
                      known_extra: set[str] | None = None, release: bool = False) -> dict[str, Any]:
    """Collar, survey, pXRF, assay and interval tables -> normalised frames (no terrain yet).
    `known_extra`: hole IDs already known from the session (Continue processing). `release`: drop the
    raw cells of the normalised pXRF / assay / interval tables (the final normalisation of a run)."""
    issues: list[Issue] = []
    failures: list[dict] = []
    _tag_collar_sources(disc.by_kind("collar"))
    collars, ci = _per_table(normalize_collars, disc.by_kind("collar"), failures, issues, ov)
    issues += ci
    planned = disc.by_kind("collar_planned")
    planned_ids: set[str] = set()
    if planned:
        try:
            pc, _ = normalize_collars(planned, ov)
            planned_ids = {h for h in pc["Hole_ID"] if isinstance(h, str) and h}
        except _FATAL:
            raise
        except Exception:  # a planned table that does not parse only loses the planned/drilled distinction
            planned_ids = set()
        issues.append(Issue("INFO", "PLANNED_COLLARS_IGNORED", "Planned/design collar tables are not used for "
                            "the model", count=len(planned)))
    if collars.empty and not known_extra:
        issues.append(Issue("ERROR", "NO_COLLAR_TABLE", "No collar table found: readings cannot be placed in 3D"))
    collars_all = collars  # before the hole filter: the audit reports every hole, filtered or not
    if filt:
        collars = collars[collars["Hole_ID"].map(filt)].reset_index(drop=True)

    known = {h for h in collars_all["Hole_ID"] if isinstance(h, str) and h} | set(known_extra or ())
    if not known:  # no collars: still identify holes (for the QA/QC report) from names/columns
        for t in disc.by_kind("pxrf"):
            for m in _GENERIC_HOLE_RE.finditer(t.source.full_path):
                known.add(canon_hole_id(m.group(0)))
    parser = SampleIdParser(known)

    surveys, si = _per_table(normalize_surveys, disc.by_kind("survey"), failures, issues, parser)
    issues += si
    surveys_all = surveys
    if filt and len(surveys):
        surveys = surveys[surveys["Hole_ID"].map(filt)].reset_index(drop=True)

    readings, values, pi = _per_table(normalize_pxrf_tables, disc.by_kind("pxrf"), failures, issues, parser, ov)
    issues += pi
    if release:
        _release_frames(disc.by_kind("pxrf"))
    pxrf_holes_all = _reading_holes(readings)
    if filt and len(readings):
        keep = readings["Hole_ID"].map(lambda h: filt(h) if h else False) | readings["Hole_Candidate"].map(
            lambda h: filt(h) if isinstance(h, str) else False)
        readings = readings[keep].reset_index(drop=True)
        values = values[values["Reading_UID"].isin(set(readings["Reading_UID"]))].reset_index(drop=True)
    assay_r, assay_v, _ = _per_table(normalize_pxrf_tables, disc.by_kind("assay"), failures, issues, parser, ov,
                                     data_kind="LAB_ASSAY")
    geology = _per_table(normalize_intervals, disc.by_kind("geology"), failures, issues, parser, "geology")
    geotech = _per_table(normalize_intervals, disc.by_kind("geotech"), failures, issues, parser, "geotech")
    if release:
        _release_frames(disc.by_kind("assay") + disc.by_kind("geology") + disc.by_kind("geotech"))

    collars = _fill_dtm(collars, files, ov, issues, connector)

    crs_texts = [x for x in collars_all["CRS_Text"].dropna().astype(str)] if len(collars_all) else []
    # v4.6 evidence for the collar CRS: what the collar and downhole/collar SURVEY tables state - their
    # preamble, column headers ("Easting (UTM 49N)"), file and folder names, and notes / metadata
    # sheets of the same workbooks. Never the DEM's CRS, never a planned or other-dataset file.
    crs_texts += _crs_evidence(disc)
    crs = detect_crs(crs_texts, ov.crs)
    if crs["status"] in ("UNKNOWN", "CONFLICTING", "PARTIAL"):
        issues.append(Issue("WARNING", f"CRS_{crs['status']}", "Coordinate reference system not confirmed; "
                            "coordinates are shown in source units without reprojection (no EPSG assigned)."))
    return {"collars": collars, "collars_all": collars_all, "planned_ids": planned_ids, "planned": len(planned),
            "surveys": surveys, "surveys_all": surveys_all, "readings": readings, "values": values,
            "pxrf_holes_all": pxrf_holes_all, "assay_r": assay_r, "assay_v": assay_v, "geology": geology,
            "geotech": geotech, "crs": crs, "issues": issues, "failures": failures, "parser": parser}


def _finish(t: dict[str, Any], terrain: TerrainResult, ctx: dict[str, Any]) -> dict[str, Any]:
    """DEM-derived collar elevations, trajectories, QA/QC, XYZ, statistics and the hole audit -
    for one terrain state (pending, or read). `t` is not modified: it is reused per phase."""
    ov, filt, files, disc = ctx["ov"], ctx["filt"], ctx["files"], ctx["disc"]
    issues = list(t["issues"])
    collars_all, surveys, surveys_all = t["collars_all"], t["surveys"], t["surveys_all"]
    geology, geotech, assay_r, parser = t["geology"], t["geotech"], t["assay_r"], t["parser"]
    collars = _apply_dem_elevation(t["collars"], terrain, issues)

    dips = list(collars["Dip"].dropna()) + (list(surveys["Dip"].dropna()) if len(surveys) else [])
    convention, conv_status = detect_dip_convention(dips, ov.dip_convention)
    if conv_status == "AMBIGUOUS_MIXED_SIGNS":
        issues.append(Issue("WARNING", "DIP_CONVENTION_AMBIGUOUS", "Dips have mixed signs; holes treated as "
                            "downward. Confirm the dip convention in the schema mapping."))
    tm = ctx.get("timer")
    with timed(tm, "coordinates"):
        trajs, ti = build_trajectories(collars, surveys, convention)
    issues += ti

    with timed(tm, "qaqc_dedupe"):
        qa = apply_qaqc(t["readings"], t["values"], collars, trajs)
    issues += qa.issues
    with timed(tm, "coordinates"):
        located = locate(qa.readings, trajs)

    all_paths = [f.full_path for f in files]
    path_area = areas_from_paths(all_paths, parser)
    collar_area = {h: a for h, a in zip(collars["Hole_ID"], collars["Area"]) if isinstance(a, str) and a}
    holes_all = sorted({h for h in set(collars["Hole_ID"]) | set(located["Hole_ID"].dropna())
                        if isinstance(h, str) and h})
    areas = assign_areas(holes_all, collar_area, path_area, ov.areas)
    collars = collars.assign(Area=collars["Hole_ID"].map(lambda h: areas.get(h, ("", ""))[0]),
                             Area_Source=collars["Hole_ID"].map(lambda h: areas.get(h, ("", ""))[1]))
    located["Area"] = located["Hole_ID"].map(lambda h: areas.get(h, ("", ""))[0] if h else "")

    # v5.3 lithology: one geological log per hole (interval-log sheet, latest revision), validated
    eoh = {h: float(d) for h, d in zip(collars["Hole_ID"], collars["Total_Depth"])
           if isinstance(h, str) and d is not None and d == d and float(d) > 0} if "Total_Depth" in collars else {}
    lith, lith_report, lith_issues = select_lithology(geology, {f.file_id: f.modified_time for f in files}, eoh)
    issues += lith_issues
    max_depth = located.groupby("Hole_ID")["Depth_m"].max().to_dict() if len(located) else {}
    if len(lith):
        for h, d in lith.groupby("Hole_ID")["To_m"].max().items():
            max_depth[h] = max(float(d), float(max_depth.get(h) or 0.0))
    traces = trace_polylines(trajs, max_depth)
    comp = completeness(collars, surveys, located, trajs, areas)
    stats = element_statistics(qa.values, located)

    # inclusion audit: every hole mentioned anywhere in the source, and why it is (not) drawn
    discovered: dict[str, set[str]] = {}
    for src, holes in (("collar", collars_all["Hole_ID"]), ("collar_planned", t["planned_ids"]),
                       ("pxrf", t["pxrf_holes_all"]),
                       ("survey", surveys_all["Hole_ID"] if len(surveys_all) else []),
                       ("geology", geology["Hole_ID"] if len(geology) else []),
                       ("geotech", geotech["Hole_ID"] if len(geotech) else []),
                       ("assay", _reading_holes(assay_r))):
        for h in holes:
            if isinstance(h, str) and h:
                discovered.setdefault(h, set()).add(src)
    for h in holes_in_paths(all_paths + list(ctx.get("other_paths") or []), discovered):
        discovered.setdefault(h, set()).add("file_name")
    pxrf_paths = [tb.source.full_path for tb in disc.by_kind("pxrf")]
    pxrf_found = t["pxrf_holes_all"] | holes_in_paths(pxrf_paths, discovered)
    filtered_out = {h for h in discovered if filt and not filt(h)}
    collar_area_all = {h: a for h, a in zip(collars_all["Hole_ID"], collars_all["Area"]) if isinstance(a, str) and a}
    audit_areas = {**assign_areas(sorted(discovered), collar_area_all, path_area, ov.areas), **areas}
    # provenance of every hole ID (v4.5): the datasets whose files name it, and the collar's dataset
    classes = ctx.get("file_classes") or {}
    hole_ds: dict[str, set[str]] = {}
    if classes:
        by_ds: dict[str, list[str]] = {}
        for f in files:
            if f.file_id in classes:
                by_ds.setdefault(classes[f.file_id], []).append(f.full_path)
        for dsn, paths in by_ds.items():
            for h in holes_in_paths(paths, discovered):
                hole_ds.setdefault(h, set()).add(dsn)
        for h in t["pxrf_holes_all"]:
            hole_ds.setdefault(h, set()).add("actual")
    collar_ds = {h: classes.get(fid, "actual") for h, fid in zip(collars_all["Hole_ID"], collars_all["Source_File_ID"])
                 } if classes and len(collars_all) else {}
    audit = hole_audit(discovered=discovered, filtered_out=filtered_out, collars_all=collars_all,
                       surveys_all=surveys_all, readings=located, pxrf_found=pxrf_found, trajectories=trajs,
                       traces=traces, areas=audit_areas, collars_final=collars, dem_samples=terrain.samples,
                       planned=t["planned_ids"], hole_datasets=hole_ds, collar_datasets=collar_ds,
                       duplicates=collars_all.attrs.get("duplicates") or {})
    shown_abs = set(audit.loc[audit["Included_Absolute_3D"], "Hole_ID"]) if len(audit) else set()
    if len(comp):
        comp["In_3D_Model"] = comp["Hole_ID"].isin(shown_abs)
    hidden = audit[~(audit["Included_Absolute_3D"] | audit["Relative_Preview_Only"])] if len(audit) else audit
    if len(hidden):
        issues.append(Issue("WARNING", "HOLES_NOT_IN_3D", "Discovered drillholes not drawn in the 3D model "
                            "(see the drillhole inclusion audit for each hole's reason)", count=int(len(hidden))))

    return {"collar": collars, "survey": surveys, "readings": located, "values": qa.values,
            "duplicates": qa.duplicates, "traces": traces, "completeness": comp, "stats": stats,
            "geology": geology, "geotech": geotech, "assay_readings": assay_r, "assay_values": t["assay_v"],
            "lithology": lith, "lithology_report": lith_report,
            "audit": audit, "terrain": terrain, "areas": areas, "crs": t["crs"],
            "dip_convention": {"convention": convention, "status": conv_status},
            "issues": issues, "unit_hints": unit_hints(located, qa.values), "planned_tables": t["planned"],
            "table_failures": list(t["failures"])}


def _apply_dem_elevation(collars: pd.DataFrame, terrain: TerrainResult, issues: list[Issue]) -> pd.DataFrame:
    """Collars without a measured elevation get the DEM value (Elevation_Source = DEM_DERIVED)
    where build_terrain verified it (confirmed CRS, valid pixel, DEM vertical datum agreeing with
    measured collars). Measured elevations are never changed or snapped."""
    if not terrain.filled or collars.empty:
        return collars
    out = collars.copy()
    n = 0
    for i in out.index:
        h = out.at[i, "Hole_ID"]
        fill = terrain.filled.get(h)
        if fill and pd.isna(out.at[i, "Elevation"]):
            out.at[i, "Elevation"] = fill["z"]
            out.at[i, "Elevation_Source"] = "DEM_DERIVED"
            n += 1
    if n:
        estimated = sum(1 for f in terrain.filled.values() if f.get("vertical_status") == "NO_SURVEYED_COLLARS")
        issues.append(Issue("INFO", "ELEVATION_DEM_DERIVED", "Collar elevation taken from the project DEM (no measured "
                            "elevation; DEM verified against measured collars)" if not estimated else
                            "Collar elevation taken from the project DEM for every hole: the collar table has no "
                            "measured elevation, so the DEM's vertical reference is used throughout (an estimate - "
                            "not survey-grade; no datum is mixed)", count=n))
    return out


def _reading_holes(readings: pd.DataFrame) -> set[str]:
    """Holes named by readings: matched IDs plus unmatched hole-like IDs (Hole_Candidate)."""
    out: set[str] = set()
    for col in ("Hole_ID", "Hole_Candidate"):
        if col in readings.columns:
            out.update(h for h in readings[col] if isinstance(h, str) and h)
    return out


def _fill_dtm(collars: pd.DataFrame, files: list[SourceFile], ov: Overrides, issues: list[Issue],
              connector: SourceConnector) -> pd.DataFrame:
    if not ov.dtm or not ov.dtm.get("file") or not ov.dtm.get("confirmed_by") or collars.empty:
        return collars
    need = collars["Elevation"].isna() & collars["Easting"].notna() & collars["Northing"].notna()
    if not need.any():
        return collars
    match = [f for f in files if file_matches(f, ov.dtm["file"]) and f.extension == ".asc"]
    if len(match) != 1:
        issues.append(Issue("WARNING", "DTM_NOT_FOUND", "Confirmed DTM file not found (ESRI ASCII .asc)"))
        return collars
    from .trajectory.dtm import AsciiGrid

    grid = AsciiGrid(connector.fetch(match[0]))
    out = collars.copy()
    filled = 0
    for i in out.index[need]:
        z = grid.sample(out.at[i, "Easting"], out.at[i, "Northing"])
        if z is not None:
            out.at[i, "Elevation"] = z
            out.at[i, "Elevation_Source"] = f"DTM:{match[0].name}"
            filled += 1
    issues.append(Issue("INFO", "ELEVATION_FROM_DTM", f"Collar elevation taken from confirmed DTM "
                        f"({ov.dtm['confirmed_by']})", count=filled))
    return out


def _summary(built: dict, disc: DiscoveryResult, files: list[SourceFile]) -> dict[str, Any]:
    r = built["readings"]
    v = built["values"]
    st = r["Validation_Status"].value_counts().to_dict() if len(r) else {}
    hole_counts = audit_summary(built["audit"])
    return {
        "source_files": len(files),
        "tables_by_kind": disc.kinds_summary(),
        "holes_collar": int(len(built["collar"])),
        "holes_with_pxrf": int(r["Hole_ID"].nunique()) if len(r) else 0,
        "holes_in_3d": hole_counts["holes_absolute_3d"],
        **hole_counts,
        "readings_total": int(len(r)),
        "readings_valid": int(st.get("VALID", 0)),
        "readings_relative_only": int(st.get("RELATIVE_ONLY", 0)),
        "readings_qc": int(st.get("QC", 0)),
        "readings_excluded": int(st.get("EXCLUDED", 0)),
        "export_duplicates_removed": int(len(built["duplicates"])),
        "repeat_readings": int((r["Repeat_Flag"] != "").sum()) if len(r) else 0,
        "pxrf_values": int(len(v)),
        "values_valid": int(v["Validation_Status"].isin(["VALID", "RELATIVE_ONLY"]).sum()) if len(v) else 0,
        "values_below_lod": int((v["Validation_Status"] == "BELOW_LOD").sum()) if len(v) else 0,
        "values_unit_unknown": int((v["Validation_Status"] == "UNIT_UNKNOWN").sum()) if len(v) else 0,
        "elements": sorted(v["Element"].unique().tolist()) if len(v) else [],
        "survey_holes": int(built["survey"]["Hole_ID"].nunique()) if len(built["survey"]) else 0,
        "areas": sorted({a for a, _ in built["areas"].values()}),
        # v5.3: geological logs drawn along the traces (holes in the model with a log, intervals, codes)
        "lithology": lithology_status(built.get("lithology_report") or [], _model_holes(built)),
    }


def _model_holes(built: dict) -> set[str]:
    """Holes drawn in the 3D model (absolute or relative preview) - the ones a log can be drawn on."""
    a = built.get("audit")
    if a is None or not len(a):
        return set()
    return set(a.loc[a["Included_Absolute_3D"] | a["Relative_Preview_Only"], "Hole_ID"])


# ----------------------------------------------------------------------------- schema mapping
def schema_report(disc: DiscoveryResult, built: dict) -> dict[str, Any]:
    """What the engine could not map with confidence. Blocking items keep data out of the
    model (never guessed) until a person confirms them in the schema mapping dialog."""
    items: list[dict[str, Any]] = []

    def table_item(t, reason: str, missing: list[str] | None = None) -> dict[str, Any]:
        headers = [c for c in t.frame.columns if c != "__row__"][:80]
        return {"type": "table", "blocking": True, "reason": reason, "kind": t.kind, "missing": missing or [],
                "file": t.source.full_path, "sheet": t.sheet,
                "rows": int(t.n_rows if t.n_rows is not None else len(t.frame)), "columns": headers,
                "mapped": {c: s for c, s in t.column_map.items() if c in headers},
                "elements": sorted({e.analyte for e in t.value_elements()}),
                "scores": {k: round(float(v), 1) for k, v in t.kind_scores.items()}}

    v, r = built["values"], built["readings"]
    for t in disc.tables:
        if t.kind == "unknown" and "not_pxrf:no_sample_or_depth_reference" in t.notes:
            # element values were measured but no hole / sample / depth column was recognised
            mapped = set(t.column_map.values())
            missing = ([] if {"Hole_ID", "Sample_ID"} & mapped else ["Hole_ID"]) + (
                [] if {"Depth_m", "From_m"} & mapped else ["Depth_m"])
            items.append(table_item(t, "unplaced_readings", missing))
        elif t.kind == "unknown":
            items.append(table_item(t, "unknown_table"))
        elif t.kind == "collar":
            missing = [f for f in ("Hole_ID", "Easting", "Northing") if f not in set(t.column_map.values())]
            if missing:
                items.append(table_item(t, "missing_columns", missing))
        elif t.kind == "pxrf" and len(r):
            # A recognised pXRF table none of whose readings could be placed because the hole or
            # depth could not be identified: the columns must be confirmed, never guessed.
            mine = r[(r["Source_File_Name"] == t.source.full_path)
                     & (r["Source_Sheet"].fillna("").astype(str) == str(t.sheet or ""))
                     & (r["Validation_Status"] != "QC")]
            if len(mine) and not mine["Validation_Status"].isin(["VALID", "RELATIVE_ONLY"]).any():
                col_reasons = mine["Exclusion_Reason"].isin(_COLUMN_REASONS)
                if col_reasons.mean() >= 0.5:
                    mapped = set(t.column_map.values())
                    missing = ([] if {"Hole_ID", "Sample_ID"} & mapped else ["Hole_ID"]) + (
                        [] if {"Depth_m", "From_m"} & mapped else ["Depth_m"])
                    items.append(table_item(t, "unplaced_readings", missing))
    if len(v):
        unk = v[v["Validation_Status"] == "UNIT_UNKNOWN"]
        if len(unk):
            m = unk.merge(r[["Reading_UID", "Source_File_Name", "Instrument_Profile"]], on="Reading_UID", how="left")
            hints = {(h["file"], h["element"]): h.get("suggested_unit_to_confirm") for h in built["unit_hints"]}
            for (fn, inst), g in m.groupby(["Source_File_Name", "Instrument_Profile"], dropna=False):
                els = sorted(g["Element"].unique().tolist())
                items.append({"type": "unit", "blocking": True, "file": str(fn),
                              "instrument": None if pd.isna(inst) else str(inst), "elements": els,
                              "values": int(len(g)),
                              "hints": {e: hints[(fn, e)] for e in els if hints.get((fn, e))}})
    c = built["collar"]
    if len(c):
        for (fn, st), g in c.groupby(["Source_File_Name", "XY_Check"]):
            if st in ("LABEL_MAGNITUDE_CONFLICT", "UNVERIFIED_GRID", "SWAPPED_BY_MAGNITUDE"):
                items.append({"type": "xy_order", "blocking": st != "SWAPPED_BY_MAGNITUDE", "file": str(fn),
                              "status": st, "holes": int(len(g))})
    dc = built["dip_convention"]
    if dc["status"] == "AMBIGUOUS_MIXED_SIGNS":
        items.append({"type": "dip_convention", "blocking": True, "status": dc["status"],
                      "current": dc["convention"]})
    crs = built["crs"]
    if crs["status"] in ("UNKNOWN", "PARTIAL", "CONFLICTING"):
        items.append({"type": "crs", "blocking": False, "status": crs["status"], "text": crs.get("text")})
    for kind in ("collar", "pxrf"):
        if not disc.by_kind(kind):
            items.append({"type": "missing", "blocking": True, "kind": kind})
    return {"needs_confirmation": any(i["blocking"] for i in items), "items": items,
            "fields": list((config.aliases().get("columns") or {}).keys()),
            "kinds": list(TABLE_KINDS), "units": ["ppm", "percent", "ppb"],
            "dip_conventions": ["negative_down", "positive_down"]}


# ----------------------------------------------------------------------------- mapping input
_MAX_RULES = 500
_COLUMN_REASONS = ("NO_HOLE_ID", "INCORRECT_HOLE_ID", "HOLE_AMBIGUOUS", "UNKNOWN_DEPTH", "NO_COLLAR")


def _clean_text(v: Any, limit: int = 500) -> str:
    return re.sub(r"[\x00-\x1f]", " ", str(v or "")).strip()[:limit]


def sanitize_mapping(data: Any, confirmed_by: str) -> dict[str, Any]:
    """Validate a mapping sent by the browser. Only known keys/values are kept; the
    confirming person is always the signed-in user (never taken from the request)."""
    if not isinstance(data, dict):
        raise ValueError("mapping must be an object")
    fields = set((config.aliases().get("columns") or {}).keys())
    who = _clean_text(confirmed_by, 200) or "dashboard user"
    out: dict[str, Any] = {}
    units = []
    for rule in list(data.get("units") or [])[:_MAX_RULES]:
        if not isinstance(rule, dict) or rule.get("unit") not in ("ppm", "percent", "ppb"):
            continue
        els = [_clean_text(e, 12) for e in (rule.get("elements") or []) if _clean_text(e, 12)][:200]
        units.append({"file": _clean_text(rule.get("file")), "elements": els, "unit": rule["unit"],
                      "confirmed_by": who})
    if units:
        out["units"] = units
    columns = []
    for rule in list(data.get("columns") or [])[:_MAX_RULES]:
        if not isinstance(rule, dict) or not isinstance(rule.get("map"), dict):
            continue
        cmap = {_clean_text(k, 200): s for k, s in rule["map"].items() if s in fields and _clean_text(k, 200)}
        if cmap and len(set(cmap.values())) == len(cmap):
            columns.append({"file": _clean_text(rule.get("file")), "map": cmap})
    if columns:
        out["columns"] = columns
    kinds = []
    for rule in list(data.get("kinds") or [])[:_MAX_RULES]:
        if isinstance(rule, dict) and rule.get("kind") in TABLE_KINDS and _clean_text(rule.get("file")):
            kinds.append({"file": _clean_text(rule.get("file")), "sheet": _clean_text(rule.get("sheet"), 200) or None,
                          "kind": rule["kind"]})
    if kinds:
        out["kinds"] = kinds
    if data.get("xy_confirmed") is True:
        out["xy_confirmed"] = True
    if data.get("dip_convention") in ("negative_down", "positive_down"):
        out["dip_convention"] = data["dip_convention"]
    crs = data.get("crs")
    if isinstance(crs, dict) and crs.get("epsg") not in (None, ""):
        try:
            epsg = int(crs["epsg"])
        except (TypeError, ValueError):
            raise ValueError("EPSG code must be a number") from None
        if not 1024 <= epsg <= 999999:
            raise ValueError("EPSG code out of range")
        out["crs"] = {"epsg": epsg, "text": _clean_text(crs.get("text"), 120) or f"EPSG:{epsg}", "confirmed_by": who}
    excl = [_clean_text(p) for p in list(data.get("exclude_files") or [])[:_MAX_RULES] if _clean_text(p)]
    if excl:
        out["exclude_files"] = excl
    roles = data.get("terrain_roles")
    if isinstance(roles, dict):  # raster file id -> role confirmed by the user (content check still applies)
        clean = {}
        for fid, role in list(roles.items())[:_MAX_RULES]:
            fid = _clean_text(fid, 200)
            if fid and re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", fid) and role in OVERRIDE_ROLES:
                clean[fid] = role
        if clean:
            out["terrain_roles"] = clean
    return out
