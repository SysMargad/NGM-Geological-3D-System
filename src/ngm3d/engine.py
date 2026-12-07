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
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import pandas as pd

from . import TEMPLATE_ID, config
from .connectors.base import SourceAccessError, SourceConnector
from .connectors.urls import InvalidSourceURL, parse_drive_url
from .discovery import DiscoveryResult, discover, file_matches
from .models import Issue, SourceFile
from .normalization import (Overrides, detect_crs, normalize_collars, normalize_intervals, normalize_pxrf_tables,
                            normalize_surveys, unit_hints)
from .normalization.areas import areas_from_paths, assign_areas, clean_folder_name
from .normalization.overrides import TABLE_KINDS
from .parsers.sample_id import _GENERIC_HOLE_RE, SampleIdParser, canon_hole_id
from .trajectory import build_trajectories, detect_dip_convention, locate, trace_polylines
from .util import fingerprint, scrub_secrets, utcnow
from .validation.completeness import completeness
from .validation.qaqc import apply_qaqc
from .validation.report import render_report
from .visualization.model import build_payload, encode_payload
from .visualization.model import model_config as build_model_config
from .visualization.stats import element_statistics

log = logging.getLogger(__name__)

STAGES = ("validate_url", "verify_access", "discover_files", "read_tables", "normalise", "qaqc_xyz",
          "build_model")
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
COUNT_KEYS = ("source_files", "holes_collar", "holes_with_pxrf", "holes_in_3d", "readings_total", "readings_valid",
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
    timings: dict[str, float] = field(default_factory=dict)
    base_tables: dict[str, pd.DataFrame] = field(default_factory=dict, repr=False)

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

    def __init__(self, fn: ProgressFn | None, timings: dict[str, float]):
        self.fn, self.timings = fn, timings
        self.stage: str | None = None
        self.t0 = time.perf_counter()

    def __call__(self, stage: str, detail: str | None = None) -> None:
        if stage != self.stage:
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


def _failure_location(exc: BaseException) -> str:
    tb = exc.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    if not tb:
        return "?"
    return f"{tb.tb_frame.f_code.co_filename.rsplit('ngm3d', 1)[-1]}:{tb.tb_lineno}"


# ----------------------------------------------------------------------------- entry point
def process(connector: SourceConnector, req: ProcessRequest, progress: ProgressFn | None = None) -> ModelResult:
    """Run the whole live pipeline. Never raises for data or access problems: the outcome is
    in ModelResult.status / error_code / message (messages contain no credentials)."""
    timings: dict[str, float] = {}
    step = _Progress(progress, timings)
    try:
        result = _process(connector, req, step)
    except (SourceAccessError, ProcessingError) as exc:
        result = ModelResult("FAILED", scrub_secrets(exc.message), exc.code)
    except Exception as exc:  # unexpected: class + code location only (messages may quote cell values)
        log.error("Processing failed: %s at %s", type(exc).__name__, _failure_location(exc))
        result = ModelResult("FAILED", f"Internal processing error ({type(exc).__name__}). Nothing was stored; "
                                       "the previous model (if any) is unchanged.", "INTERNAL_ERROR")
    step.close()
    result.timings = timings
    return result


def _process(connector: SourceConnector, req: ProcessRequest, step: _Progress) -> ModelResult:
    step("validate_url")
    try:
        parse_drive_url(req.source_url)
    except InvalidSourceURL as exc:
        raise ProcessingError("INVALID_URL", f"{exc}. Paste a Google Drive folder link "
                              "(https://drive.google.com/drive/folders/...).") from None

    step("verify_access")
    root = connector.resolve(req.source_url)
    source = {"type": root.source_type, "id": root.id, "name": root.name, "kind": root.kind, "url": req.source_url}
    ov = Overrides.from_dict(req.mapping)
    filt = _hole_filter(req.holes)

    step("discover_files")
    files = connector.list_files(root)
    manifest_files = [f.manifest_entry() for f in sorted(files, key=lambda f: (f.path, f.name, f.file_id))]
    if not files:
        raise ProcessingError("EMPTY_SOURCE", f"No files were found under '{root.name}'. Check that the link points "
                                              "to the project data folder.")
    source_fp = fingerprint([(f["file_id"], f["checksum"] or f["modified_time"] or f["size"]) for f in manifest_files]
                            + [sorted(req.holes or []), ov.raw])

    step("read_tables", f"0/{len(files)}")
    disc = discover(files, connector.fetch, exclude=ov.is_excluded, column_map=ov.column_map_for,
                    kind_for=ov.kind_for, on_file=lambda i, n, sf: step("read_tables", f"{i}/{n}"))

    step("normalise")
    built = _normalise(disc, files, ov, filt, connector, step)
    summary = _summary(built, disc, files)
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
            "synthetic": root.source_type == "memory_fixture"}

    placeable = summary["readings_valid"] + summary["readings_relative_only"]
    status, code = "MODEL_READY", None
    message = (f"{summary['holes_in_3d']} drillholes and {summary['readings_valid']} pXRF readings placed in 3D "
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
    meta["status"] = ("validated" if summary["readings_valid"] > 0 else
                      "relative_only" if summary["readings_relative_only"] > 0 else "no_3d_model")

    step("build_model")
    base = {"collar": built["collar"], "survey": built["survey"], "pxrf_3d_coordinates": built["readings"],
            "pxrf_values": built["values"], "pxrf_duplicates": built["duplicates"], "traces": built["traces"],
            "pxrf_statistics": built["stats"], "completeness": built["completeness"],
            "geology": built["geology"], "geotech": built["geotech"],
            "assay_readings": built["assay_readings"], "assay_values": built["assay_values"]}
    payload = payload_gz = cfg = None
    if status == "MODEL_READY":
        payload = build_payload(base, {k: meta[k] for k in ("project_name", "source_name", "source_id",
                                                             "processed_at", "engine_version", "crs",
                                                             "dip_convention", "status", "hole_filter",
                                                             "synthetic")})
        payload_gz = encode_payload(payload)
        cfg = build_model_config(payload, hashlib.sha256(payload_gz).hexdigest())

    readings = built["readings"]
    qaqc_report = {"summary": summary, "issues": [i.as_dict() for i in built["issues"]],
                   "unit_hints": built["unit_hints"], "dip_convention": built["dip_convention"], "crs": built["crs"],
                   "exclusions_by_reason": (readings[readings["Exclusion_Reason"] != ""]["Exclusion_Reason"]
                                            .value_counts().to_dict() if len(readings) else {})}
    qaqc_report = json.loads(json.dumps(qaqc_report, default=str))
    manifest = {"source": source, "listed_at": processed_at, "fingerprint": source_fp, "files": manifest_files,
                "discovery": disc.file_reports}
    report_md = render_report(meta, built, summary, disc)
    return ModelResult(status=status, message=message, error_code=code, source=source, project_name=project_name,
                       processed_at=processed_at, summary=summary, qaqc_report=qaqc_report, manifest=manifest,
                       schema=schema, payload=payload, payload_gz=payload_gz, model_config=cfg, report_md=report_md,
                       base_tables=base)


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
def _normalise(disc: DiscoveryResult, files: list[SourceFile], ov: Overrides, filt, connector: SourceConnector,
               step: _Progress) -> dict[str, Any]:
    issues: list[Issue] = []
    collars, ci = normalize_collars(disc.by_kind("collar"), ov)
    issues += ci
    planned = disc.by_kind("collar_planned")
    if planned:
        issues.append(Issue("INFO", "PLANNED_COLLARS_IGNORED", "Planned/design collar tables are not used for "
                            "the model", count=len(planned)))
    if collars.empty:
        issues.append(Issue("ERROR", "NO_COLLAR_TABLE", "No collar table found: readings cannot be placed in 3D"))
    if filt:
        collars = collars[collars["Hole_ID"].map(filt)].reset_index(drop=True)

    known = set(collars["Hole_ID"])
    if not known:  # no collars: still identify holes (for the QA/QC report) from names/columns
        for t in disc.by_kind("pxrf"):
            for m in _GENERIC_HOLE_RE.finditer(t.source.full_path):
                known.add(canon_hole_id(m.group(0)))
    parser = SampleIdParser(known)

    surveys, si = normalize_surveys(disc.by_kind("survey"), parser)
    issues += si
    if filt and len(surveys):
        surveys = surveys[surveys["Hole_ID"].map(filt)].reset_index(drop=True)

    readings, values, pi = normalize_pxrf_tables(disc.by_kind("pxrf"), parser, ov)
    issues += pi
    if filt and len(readings):
        keep = readings["Hole_ID"].map(lambda h: filt(h) if h else False) | readings["Hole_Candidate"].map(
            lambda h: filt(h) if isinstance(h, str) else False)
        readings = readings[keep].reset_index(drop=True)
        values = values[values["Reading_UID"].isin(set(readings["Reading_UID"]))].reset_index(drop=True)
    assay_r, assay_v, _ = normalize_pxrf_tables(disc.by_kind("assay"), parser, ov, data_kind="LAB_ASSAY")
    geology = normalize_intervals(disc.by_kind("geology"), parser, "geology")
    geotech = normalize_intervals(disc.by_kind("geotech"), parser, "geotech")

    collars = _fill_dtm(collars, files, ov, issues, connector)

    step("qaqc_xyz")
    dips = list(collars["Dip"].dropna()) + (list(surveys["Dip"].dropna()) if len(surveys) else [])
    convention, conv_status = detect_dip_convention(dips, ov.dip_convention)
    if conv_status == "AMBIGUOUS_MIXED_SIGNS":
        issues.append(Issue("WARNING", "DIP_CONVENTION_AMBIGUOUS", "Dips have mixed signs; holes treated as "
                            "downward. Confirm the dip convention in the schema mapping."))
    trajs, ti = build_trajectories(collars, surveys, convention)
    issues += ti

    qa = apply_qaqc(readings, values, collars, trajs)
    issues += qa.issues
    located = locate(qa.readings, trajs)

    all_paths = [f.full_path for f in files]
    path_area = areas_from_paths(all_paths, parser)
    collar_area = {h: a for h, a in zip(collars["Hole_ID"], collars["Area"]) if isinstance(a, str) and a}
    holes_all = sorted(set(collars["Hole_ID"]) | set(located["Hole_ID"].dropna()))
    areas = assign_areas(holes_all, collar_area, path_area, ov.areas)
    collars = collars.assign(Area=collars["Hole_ID"].map(lambda h: areas[h][0]),
                             Area_Source=collars["Hole_ID"].map(lambda h: areas[h][1]))
    located["Area"] = located["Hole_ID"].map(lambda h: areas.get(h, ("", ""))[0] if h else "")

    max_depth = located.groupby("Hole_ID")["Depth_m"].max().to_dict() if len(located) else {}
    traces = trace_polylines(trajs, max_depth)
    comp = completeness(collars, surveys, located, trajs, areas)
    stats = element_statistics(qa.values, located)

    crs_texts = [x for x in collars["CRS_Text"].dropna().astype(str)] if len(collars) else []
    for t in disc.by_kind("collar"):
        crs_texts += t.preamble + [t.source.name, t.sheet or ""]
    crs = detect_crs(crs_texts, ov.crs)
    if crs["status"] in ("UNKNOWN", "CONFLICTING", "PARTIAL"):
        issues.append(Issue("WARNING", f"CRS_{crs['status']}", "Coordinate reference system not confirmed; "
                            "coordinates are shown in source units without reprojection (no EPSG assigned)."))

    return {"collar": collars, "survey": surveys, "readings": located, "values": qa.values,
            "duplicates": qa.duplicates, "traces": traces, "completeness": comp, "stats": stats,
            "geology": geology, "geotech": geotech, "assay_readings": assay_r, "assay_values": assay_v,
            "areas": areas, "crs": crs, "dip_convention": {"convention": convention, "status": conv_status},
            "issues": issues, "unit_hints": unit_hints(located, qa.values), "planned_tables": len(planned)}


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
    return {
        "source_files": len(files),
        "tables_by_kind": disc.kinds_summary(),
        "holes_collar": int(len(built["collar"])),
        "holes_with_pxrf": int(r["Hole_ID"].nunique()) if len(r) else 0,
        "holes_in_3d": int(built["completeness"]["In_3D_Model"].sum()) if len(built["completeness"]) else 0,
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
    return out
