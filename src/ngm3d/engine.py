"""Live processing engine: one Google Drive link in, one in-memory 3D model out.

    validate URL -> verify access -> recursive discovery -> classify tables -> parse ->
    normalise -> QA/QC -> XYZ -> statistics -> 3D model payload

Nothing is written to disk. Source files are downloaded into memory, parsed and released;
the result (ModelResult) lives only in the caller's memory - the user's dashboard session -
until it is replaced, cleared or the session expires. There is no archive, registry,
version history or database. The same engine and the same visualization template are used
for every dataset: nothing here is specific to one project.
"""

from __future__ import annotations

import fnmatch
import gc
import hashlib
import json
import logging
import re
import secrets
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

import pandas as pd

from . import TEMPLATE_ID, config
from .connectors.base import SourceAccessError, SourceConnector
from .connectors.drive_errors import RESOLUTION, drive_link
from .connectors.urls import InvalidSourceURL, parse_drive_url
from .discovery import DiscoveryResult, discover, file_matches
from .discovery.scope import TIER_PRIORITY, ScanScope, relevant_file
from .models import Issue, SourceFile
from .normalization import (Overrides, detect_crs, normalize_collars, normalize_intervals, normalize_pxrf_tables,
                            normalize_surveys, unit_hints)
from .normalization.areas import areas_from_paths, assign_areas, clean_folder_name
from .normalization.overrides import TABLE_KINDS
from .parsers.sample_id import _GENERIC_HOLE_RE, SampleIdParser, canon_hole_id
from .terrain import TerrainResult, build_terrain
from .terrain.classify import OVERRIDE_ROLES, descend_folder, is_raster, keep_file
from .terrain.drive_io import ReadLimit
from .trajectory import build_trajectories, detect_dip_convention, locate, trace_polylines
from .util import fingerprint, memory_mb, scrub_secrets, utcnow
from .validation.audit import audit_summary, hole_audit, holes_in_paths
from .validation.completeness import completeness
from .validation.qaqc import apply_qaqc
from .validation.report import render_report
from .visualization.model import audit_records, build_payload, encode_payload
from .visualization.model import model_config as build_model_config
from .visualization.stats import element_statistics

log = logging.getLogger(__name__)

# Progressive order: the drillhole + pXRF model is built (and, with `on_model`, handed out) before
# terrain; terrain then updates the model. A terrain failure never removes the drillhole model.
STAGES = ("validate_url", "verify_access", "discover_files", "read_tables", "normalise", "qaqc_xyz",
          "build_model", "terrain", "terrain_model")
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
                 cancelled: Callable[[], bool] | None = None):
        self.fn, self.timings = fn, timings
        self.last_ok: str | None = None  # last stage that completed (diagnostics)
        self.failed_stage: str | None = None
        self.cancelled = cancelled or (lambda: False)
        self.stage: str | None = None
        self.t0 = time.perf_counter()

    def __call__(self, stage: str, detail: str | None = None) -> None:
        if self.cancelled():
            raise ProcessingError("CANCELLED", "Processing was cancelled. Nothing was stored; the previous model "
                                               "(if any) is unchanged.")
        if stage != self.stage:
            if self.stage:
                self.last_ok = self.stage
            self.close()
            self.stage, self.t0 = stage, time.perf_counter()
        if self.fn:
            try:
                self.fn(stage, detail)
            except Exception:  # a progress display must never break processing
                pass

    def close(self) -> None:
        if self.stage:
            self.timings[self.stage] = round(self.timings.get(self.stage, 0.0) + time.perf_counter() - self.t0, 3)
            self.stage = None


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


def _diagnostic(diag_id: str, category: str, step: _Progress, st: _RunState, exc: BaseException | None,
                t0: float, resolution: str | None = None) -> dict[str, Any]:
    rss, peak = memory_mb()
    health = st.listing
    d: dict[str, Any] = {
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
            "file_reports": files}


def _log_run(result: "ModelResult", d: dict[str, Any]) -> None:
    """One structured line per run - run ID, codes, counts, timing, memory, code location; no
    names, links, Drive IDs, values or messages."""
    s = result.summary or {}
    rq = d.get("drive_request") or {}
    line = ("run diag=%s status=%s code=%s run_status=%s category=%s stage=%s last_ok=%s exception=%s "
            "seconds=%s rss_mb=%s peak_mb=%s files_listed=%s files_read=%s drive_issues=%s drive_requests=%s "
            "drive_backend_errors=%s drive_strategy=%s drive_circuit_open=%s drive_failed=%s location=%s")
    args = (d.get("id"), result.status, result.error_code, s.get("run_status") or ("FAILED" if not result.ok else None),
            d.get("category"), d.get("stage"), d.get("last_ok"), d.get("exception_type"), d.get("seconds"),
            d.get("rss_mb"), d.get("peak_rss_mb"), d.get("files_listed"), d.get("files_read"),
            s.get("access_issues_by_category") or d.get("drive_category") or {}, d.get("drive_requests"),
            d.get("drive_backend_errors"), d.get("drive_strategy"), d.get("drive_circuit_open"),
            f"{rq.get('method')}/{rq.get('strategy') or '-'}/http{rq.get('http_status')}/{rq.get('reason') or '-'}"
            if rq else "-", " <- ".join(reversed(d.get("location") or [])) or "-")
    (log.error if d.get("category") in ("internal", "memory") else log.info)(line, *args)


# ----------------------------------------------------------------------------- entry point
def process(connector: SourceConnector, req: ProcessRequest, progress: ProgressFn | None = None,
            cancelled: Callable[[], bool] | None = None,
            on_model: Callable[["ModelResult"], None] | None = None) -> ModelResult:
    """Run the whole live pipeline. Never raises for data or access problems: the outcome is
    in ModelResult.status / error_code / message (messages contain no credentials); a failed
    run carries `diagnostic` and the Discovery & Processing report of what it reached.
    `cancelled()` returning True stops the run at the next step (status FAILED, CANCELLED).
    `on_model(result)` receives the drillhole + pXRF model as soon as it exists - before terrain
    is read - so it can be shown at once; the returned result is the final one (with terrain)."""
    timings: dict[str, float] = {}
    step = _Progress(progress, timings, cancelled)
    st = _RunState()
    diag_id = secrets.token_hex(4)
    if hasattr(connector, "diag_id"):  # Drive request log lines carry the run's diagnostic ID
        connector.diag_id = diag_id
    t0 = time.perf_counter()
    try:
        result = _process(connector, req, step, st, on_model, diag_id, t0)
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
    step.close()
    result.timings = timings
    _log_run(result, result.diagnostic)
    return result


def _process(connector: SourceConnector, req: ProcessRequest, step: _Progress, st: _RunState,
             on_model: Callable[["ModelResult"], None] | None = None, diag_id: str = "",
             t0: float = 0.0) -> ModelResult:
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

    # Stage 1: relevant source metadata (scan scope: drilling / drone / raw-data folders first,
    # administration and budget folders never entered, other acquisition folders only for
    # relevant files - discovery/scope.py)
    step("discover_files")
    listing = st.listing
    files = connector.list_tree(root, keep_file, descend_folder, listing,
                                progress=lambda nf, nk: step("discover_files", f"{nf} folders · {nk} files"),
                                scope=ScanScope())
    st.files = files
    file_tiers: dict[str, int] = listing.pop("file_tiers", {}) or {}
    manifest_files = [f.manifest_entry() for f in sorted(files, key=lambda f: (f.path, f.name, f.file_id))]
    if not files:
        raise ProcessingError("EMPTY_SOURCE", f"No data files (tables or rasters) were found under '{root.name}'. "
                                              "Check that the link points to the project folder.")

    # Stage 2: collar / survey / pXRF tables, one file at a time (bounded, in memory)
    step("read_tables", f"0/{len(files)}")

    def on_file(i: int, n: int, sf: SourceFile) -> None:
        st.item, st.files_read = sf.full_path, i - 1
        step("read_tables", f"{i}/{n}")
    disc = discover(files, connector.fetch, exclude=ov.is_excluded, column_map=ov.column_map_for,
                    kind_for=ov.kind_for, on_file=on_file)
    st.disc, st.item, st.files_read = disc, None, len(disc.file_reports)
    gc.collect()  # file bytes and raw grids of the read phase are released here

    step("normalise")
    tables = _normalise_tables(disc, files, ov, filt, connector)
    ctx = {"root": root, "req": req, "ov": ov, "filt": filt, "files": files, "manifest_files": manifest_files,
           "listing": listing, "file_tiers": file_tiers, "disc": disc, "other_paths": listing.pop("paths", []),
           "source_fp": fingerprint([(f["file_id"], f["checksum"] or f["modified_time"] or f["size"])
                                     for f in manifest_files] + [sorted(req.holes or []), ov.raw])}

    # Stage 3: the drillhole + pXRF model, without waiting for terrain
    has_rasters = any(is_raster(f) for f in files)
    pending = TerrainResult(status="PENDING" if has_rasters else "NO_TERRAIN",
                            message="Terrain is read after the drillhole model is shown." if has_rasters else
                            "No raster (DEM, DSM or orthophoto) was found under the folder.")
    step("qaqc_xyz")
    built = _finish(tables, pending, ctx)
    step("build_model")
    result: ModelResult | None = None
    if on_model is not None and has_rasters:
        result = _assemble(ctx, built)
        if result.ok:
            result.phase = "drillholes"
            st.delivered = result
            on_model(result)

    # Stages 4-8: terrain sources, DEM, orthophoto, DEM-derived collar elevations, updated scene.
    # Optional: a failure here keeps the drillhole model and reports the terrain problem.
    try:
        step("terrain")
        terrain = build_terrain(connector, files, tables["collars"], tables["crs"], ov.terrain_roles,
                                progress=lambda d: step("terrain", d), cancelled=step.cancelled)
        step("terrain_model")
        # DEM samples / derived elevations change collars and audit reasons: recompute; otherwise
        # only the terrain state changes
        final = _assemble(ctx, _finish(tables, terrain, ctx) if (terrain.filled or terrain.samples)
                          else {**built, "terrain": terrain})
    except (ProcessingError, ReadLimit) as exc:  # cancellation / time limit
        if st.delivered is None:
            raise
        cancelled = getattr(exc, "code", "") == "CANCELLED"
        return _terrain_stopped(st.delivered, "CANCELLED" if cancelled else "FAILED",
                                "Terrain was cancelled; the drillhole model is complete without it." if cancelled else
                                f"Terrain stopped ({getattr(exc, 'code', '')}); the drillhole model is shown "
                                "without it.")
    except Exception as exc:  # incl. MemoryError and Drive errors: terrain never removes the model
        gc.collect()
        d = _diagnostic(diag_id, "memory" if isinstance(exc, MemoryError) else "internal", step, st, exc, t0)
        log.error("terrain stage failed diag=%s exception=%s location=%s", diag_id, type(exc).__name__,
                  " <- ".join(reversed(d["location"])) or "-")
        if result is None:
            result = _assemble(ctx, built)
        return _terrain_stopped(result, "FAILED", f"Terrain could not be applied ({type(exc).__name__}, diagnostic "
                                                  f"ID {diag_id}); the drillhole model is shown without it.", d)
    final.phase = "complete"
    return final


def _terrain_stopped(result: ModelResult, status: str, message: str, diag: dict | None = None) -> ModelResult:
    """The drillhole model with a terrain stage that stopped (cancelled / failed)."""
    result.phase = "complete"
    result.terrain_report = {**(result.terrain_report or {}), "status": status, "message": message}
    result.terrain_gz = None
    result.summary["terrain_status"] = status
    if result.summary.get("run_status") == "SUCCESS":
        result.summary["run_status"] = "PARTIAL_SUCCESS"
    disc = result.discovery
    for stp in disc.get("steps", []):
        if stp.get("key") in ("terrain", "dem", "ortho") and stp.get("state") == "pending":
            stp.update(state="warning", detail=message)
    disc["run_status"] = result.summary.get("run_status")
    if diag:
        result.diagnostic = {**result.diagnostic, "terrain": diag}
        disc["diagnostic"] = public_diagnostic(diag)
    result.message = result.message.replace(" Terrain (DEM / orthophoto) is being added.", "") + " " + message
    return result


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
    summary = _summary(built, disc, files)
    summary.update(_terrain_summary(terrain, built))
    summary["folders_listed"] = listing.get("folders")
    summary["folders_skipped"] = listing.get("skipped_folders")
    summary["items_listed"] = listing.get("items")
    access = _access_issues(listing, disc, terrain, files, ctx["file_tiers"])
    summary.update(_access_summary(listing, access))
    summary["tables_not_processed"] = len(built.get("table_failures") or [])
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
    message = (f"{summary['holes_discovered']} drillholes discovered: {summary['holes_absolute_3d']} in absolute 3D, "
               f"{summary['holes_relative_only']} in relative preview only, {summary['holes_excluded']} not drawn "
               f"(reasons in the drillhole inclusion audit); {summary['readings_valid']} pXRF readings placed in 3D "
               f"({len(summary['elements'])} elements/oxides).")
    if filt and built["collar"].empty and summary["readings_total"] == 0:
        status, code = "NO_MODEL", "NO_HOLES_MATCH_FILTER"
        message = "No drillhole in the source matches the hole filter."
    elif placeable == 0 or summary["values_valid"] == 0:
        status = "NEEDS_MAPPING" if schema["needs_confirmation"] else "NO_MODEL"
        code = status
        message = "No 3D model could be built: " + "; ".join(_no_model_reasons(disc, built, summary)) + "."
        if status == "NEEDS_MAPPING":
            message += " Confirm the schema mapping to continue."
    problems = len(access) + summary["tables_not_processed"] + len(limited)
    run_status = ("FAILED" if status != "MODEL_READY" and not placeable else
                  "PARTIAL_SUCCESS" if problems else "SUCCESS")
    summary["run_status"] = run_status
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
        message = "Partial success: " + "; ".join(parts) + " - see Discovery & Processing. " + message
    if terrain.status == "PENDING" and status == "MODEL_READY":
        message += " Terrain (DEM / orthophoto) is being added."
    meta["status"] = ("validated" if summary["readings_valid"] > 0 else
                      "relative_only" if summary["readings_relative_only"] > 0 else "no_3d_model")

    base = {"collar": built["collar"], "survey": built["survey"], "pxrf_3d_coordinates": built["readings"],
            "pxrf_values": built["values"], "pxrf_duplicates": built["duplicates"], "traces": built["traces"],
            "pxrf_statistics": built["stats"], "completeness": built["completeness"], "audit": built["audit"],
            "geology": built["geology"], "geotech": built["geotech"],
            "assay_readings": built["assay_readings"], "assay_values": built["assay_values"]}
    payload = payload_gz = cfg = None
    if status == "MODEL_READY":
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
    try:
        report_md = render_report(meta, built, summary, disc)
    except Exception as exc:  # the written report is optional: never lose the model for it
        log.error("report rendering failed exception=%s location=%s", type(exc).__name__,
                  " <- ".join(reversed(code_location(exc))) or "-")
        report_md = f"The written report could not be rendered ({type(exc).__name__})."
    terrain_gz = encode_payload(terrain.payload()) if terrain.patches and status == "MODEL_READY" else None
    discovery = _discovery_checklist(root, listing, disc, built, summary, terrain, status, access, run_status)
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
                       discovery=discovery, base_tables=base)


def _label_patches(terrain: TerrainResult, areas: dict[str, tuple[str, str]]) -> None:
    for p in terrain.patches:
        names = [areas.get(h, ("", ""))[0] for h in p["holes"]]
        names = [n for n in names if n]
        p["label"] = max(set(names), key=names.count) if names else p["id"]
        p["areas"] = sorted(set(names))


def _terrain_summary(terrain: TerrainResult, built: dict) -> dict[str, Any]:
    used = lambda what: sorted({r["name"] for r in terrain.rasters if what in r.get("used_for", [])})  # noqa: E731
    c = built["collar"]
    return {"terrain_status": terrain.status,
            "terrain_rasters_found": len(terrain.rasters),
            "terrain_dem_used": used("terrain geometry"), "terrain_texture_used": used("terrain texture"),
            "terrain_patches": len(terrain.patches),
            "collars_dem_derived": int((c["Elevation_Source"] == "DEM_DERIVED").sum()) if len(c) else 0,
            "collars_measured_elevation": int((c["Elevation_Source"] == "SURVEY_MEASURED").sum()) if len(c) else 0,
            "terrain_read_mb": round(terrain.bytes_read / 1048576, 1)}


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
            "shortcut_id", "request", "circuit_open")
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
                         run_status: str = "SUCCESS") -> dict[str, Any]:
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
    pending = terrain.status == "PENDING"

    def rasters_with(roles):
        return [{"name": r["name"], "path": r["path"], "file_id": r["file_id"], "status": r["status"],
                 "used": bool(r.get("used_for"))} for r in rasters if r.get("role") in roles]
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
         if rasters_with(("dem", "dsm")) else "missing", "count": len(rasters_with(("dem", "dsm"))),
         "files": rasters_with(("dem", "dsm"))},
        {"key": "ortho", "state": "pending" if pending else "done" if a.get("terrain_texture_used") else "warning"
         if rasters_with(("ortho",)) else "missing", "count": len(rasters_with(("ortho",))),
         "files": rasters_with(("ortho",))},
        {"key": "crs", "state": "done" if crs.get("status") in ("STATED_IN_SOURCE", "CONFIRMED_BY_USER") else "warning",
         "count": None, "detail": f"{crs.get('status')} {('EPSG:' + str(crs['epsg'])) if crs.get('epsg') else ''}".strip()},
        {"key": "terrain", "state": "pending" if pending else "done" if terrain.status == "READY" else "warning"
         if terrain.status in ("PARTIAL", "FLAT_ONLY", "NOT_ALIGNED", "FAILED") else "missing",
         "count": len(terrain.patches),
         "detail": terrain.message},
        {"key": "holes", "state": "done" if a.get("holes_absolute_3d") else "warning",
         "count": a.get("holes_absolute_3d"),
         "detail": f"{a.get('holes_discovered', 0)} discovered, {a.get('holes_absolute_3d', 0)} absolute 3D, "
                   f"{a.get('holes_relative_only', 0)} relative only, {a.get('holes_excluded', 0)} not drawn, "
                   f"{a.get('collars_dem_derived', 0)} DEM-derived elevations"},
        {"key": "model", "state": "done" if status == "MODEL_READY" else "missing", "count": None, "detail": status},
    ]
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
            holes.append({"id": r["Hole_ID"], "e": float(r["Easting"]), "n": float(r["Northing"]),
                          "z": float(z) if z is not None else None, "mode": mode})
    return {"crs": built["crs"], "holes": holes}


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


def _normalise_tables(disc: DiscoveryResult, files: list[SourceFile], ov: Overrides, filt,
                      connector: SourceConnector) -> dict[str, Any]:
    """Collar, survey, pXRF, assay and interval tables -> normalised frames (no terrain yet)."""
    issues: list[Issue] = []
    failures: list[dict] = []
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
    if collars.empty:
        issues.append(Issue("ERROR", "NO_COLLAR_TABLE", "No collar table found: readings cannot be placed in 3D"))
    collars_all = collars  # before the hole filter: the audit reports every hole, filtered or not
    if filt:
        collars = collars[collars["Hole_ID"].map(filt)].reset_index(drop=True)

    known = {h for h in collars_all["Hole_ID"] if isinstance(h, str) and h}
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

    collars = _fill_dtm(collars, files, ov, issues, connector)

    crs_texts = [x for x in collars_all["CRS_Text"].dropna().astype(str)] if len(collars_all) else []
    for t in disc.by_kind("collar"):
        crs_texts += t.preamble + [t.source.name, t.sheet or ""]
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
    trajs, ti = build_trajectories(collars, surveys, convention)
    issues += ti

    qa = apply_qaqc(t["readings"], t["values"], collars, trajs)
    issues += qa.issues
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

    max_depth = located.groupby("Hole_ID")["Depth_m"].max().to_dict() if len(located) else {}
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
    audit = hole_audit(discovered=discovered, filtered_out=filtered_out, collars_all=collars_all,
                       surveys_all=surveys_all, readings=located, pxrf_found=pxrf_found, trajectories=trajs,
                       traces=traces, areas=audit_areas, collars_final=collars, dem_samples=terrain.samples,
                       planned=t["planned_ids"])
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
        issues.append(Issue("INFO", "ELEVATION_DEM_DERIVED", "Collar elevation taken from the project DEM (no measured "
                            "elevation; DEM verified against measured collars)", count=n))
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
    }


# ----------------------------------------------------------------------------- schema mapping
def schema_report(disc: DiscoveryResult, built: dict) -> dict[str, Any]:
    """What the engine could not map with confidence. Blocking items keep data out of the
    model (never guessed) until a person confirms them in the schema mapping dialog."""
    items: list[dict[str, Any]] = []

    def table_item(t, reason: str, missing: list[str] | None = None) -> dict[str, Any]:
        headers = [c for c in t.frame.columns if c != "__row__"][:80]
        return {"type": "table", "blocking": True, "reason": reason, "kind": t.kind, "missing": missing or [],
                "file": t.source.full_path, "sheet": t.sheet, "rows": int(len(t.frame)), "columns": headers,
                "mapped": {c: s for c, s in t.column_map.items() if c in headers},
                "elements": sorted({e.analyte for e in t.value_elements()}),
                "scores": {k: round(float(v), 1) for k, v in t.kind_scores.items()}}

    v, r = built["values"], built["readings"]
    for t in disc.tables:
        if t.kind == "unknown":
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
