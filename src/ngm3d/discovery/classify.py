"""Classify detected tables by combining column roles, content and file/sheet names.

Kinds: collar, collar_planned, survey, survey_planned, pxrf, assay, geology, geotech, unknown.
"""

from __future__ import annotations

import re

from ..models import RawTable
from ..parsers.sample_id import canon_hole_id
from ..parsers.values import parse_number

KW = {
    "collar": r"collar|coordinates|hole ?location|координат|байршил|drillhole ?database|drilling ?database",
    "planned": r"\bplan(ned|ning|s)?\b|design|proposed|төлөвлөгөө|төлөвлөсөн|төлөвлөлт|төсөл",
    "sampling": r"sampling|sample ?(register|list|sheet|interval|dispatch|submission)|дээж",
    "survey": r"survey|downhole|down ?hole|inclinometer|инклин|gyro|reflex|deviation|хазайлт",
    "pxrf": r"p ?xrf|\bxrf\b|vanta|bruker|niton|titan|olympus|evident|tracer",
    "assay": r"assay|\blab\b|laborator|\bals\b|\bsgs\b|intertek|alex ?stewart|\bicp|fire ?assay|шинжилгээ|лаборатори",
    "geology": r"geolog|litholog|\blith|чулуулаг|геологи",
    "geotech": r"geotech|\brqd\b|recovery|геотехник",
}


def _kw(text: str, key: str) -> bool:
    return re.search(KW[key], text, re.IGNORECASE) is not None


def _rows_per_hole(table: RawTable) -> float:
    col = table.std_col("Hole_ID")
    if not col or table.frame.empty:
        return 0.0
    holes = table.frame[col].map(canon_hole_id).dropna()
    if holes.empty:
        return 0.0
    return len(holes) / max(1, holes.nunique())


def measured_rows(table: RawTable, sample: int = 400) -> int:
    """Rows (of the first `sample`) with at least two numeric element values - measurement values,
    not empty template columns or a sampling sheet waiting for results."""
    cols = [e.column for e in table.value_elements() if e.column in table.frame.columns]
    if len(cols) < 2 or table.frame.empty:
        return 0
    dc = "decimal_comma" in table.notes
    n = 0
    for row in table.frame[cols].head(sample).itertuples(index=False):
        k = 0
        for v in row:
            if v is not None and parse_number(v, dc) is not None:
                k += 1
                if k >= 2:
                    n += 1
                    break
    return n


def pxrf_evidence(table: RawTable, text: str) -> list[str]:
    """Why a table is a pXRF measurement table beyond its element columns (empty: no evidence)."""
    roles = set(table.column_map.values())
    ev = []
    if _kw(text, "pxrf"):
        ev.append("pxrf_name")
    if table.instrument_profile and table.instrument_profile != "generic":
        ev.append("instrument_profile")
    if roles & {"Measurement_ID", "Instrument", "Instrument_Serial", "Measurement_Method", "Beam_Status"}:
        ev.append("instrument_columns")
    if any(e.role in ("error", "lod") for e in table.element_columns):
        ev.append("error_or_lod_columns")
    return ev


def classify_table(table: RawTable) -> str:
    roles = set(table.column_map.values())
    n_el = len(table.value_elements())
    text = " ".join([table.source.path, table.source.name, table.sheet or ""] + table.preamble[:3]).lower()
    has = roles.__contains__
    rph = _rows_per_hole(table)
    scores: dict[str, float] = {}
    table.notes = [n for n in table.notes if not n.startswith("not_pxrf:")]

    if has("Hole_ID") and has("Easting") and has("Northing"):
        s = 6 + sum(has(c) for c in ("Elevation", "Azimuth", "Dip", "Total_Depth")) + 3 * _kw(text, "collar")
        s -= 3 * (n_el >= 3) + 2 * (has("From_m") and has("To_m")) + 2 * (rph > 3)
        scores["collar"] = s

    if has("Hole_ID") and (has("Depth_m") or has("From_m")) and (has("Azimuth") or has("Dip")) and not has("Easting"):
        s = 5 + 2 * (has("Azimuth") and has("Dip")) + 4 * _kw(text, "survey") + 2 * (rph > 1.5)
        s -= 4 * (n_el >= 3)
        scores["survey"] = s

    # pXRF (v4.5): element columns are not enough - the table must hold measurement VALUES (numbers
    # in at least two element columns), a sample / depth / hole reference, and must not be a geology
    # log or a sampling sheet without any instrument evidence
    not_pxrf = ""
    if n_el >= 2:
        evidence = pxrf_evidence(table, text)
        if measured_rows(table) == 0:
            not_pxrf = "no_measurement_values"
        elif not (has("Sample_ID") or has("Measurement_ID") or has("Depth_m") or has("From_m") or has("Hole_ID")):
            # measured values without a recognised reference column: a schema-mapping question
            # (which column is the hole / sample / depth) - never guessed, never silently dropped
            not_pxrf = "no_sample_or_depth_reference"
        elif not evidence and (has("Lithology") or has("Lith_Code") or _kw(text, "geology")):
            not_pxrf = "geology_log_without_pxrf_evidence"
        elif not evidence and _kw(text, "sampling"):
            not_pxrf = "sampling_sheet_without_pxrf_evidence"
        if not_pxrf:
            table.notes.append(f"not_pxrf:{not_pxrf}")
    if n_el >= 2 and not not_pxrf:
        s = 2 * min(n_el, 6) + 4 * _kw(text, "pxrf") + (has("Sample_ID") or has("Measurement_ID"))
        s += 2 * bool(table.instrument_profile and table.instrument_profile != "generic")
        s -= 4 * _kw(text, "assay") * (not _kw(text, "pxrf"))
        scores["pxrf"] = s
        if _kw(text, "assay") and not _kw(text, "pxrf"):
            scores["assay"] = 2 * min(n_el, 6) + 5 + 2 * (has("From_m") and has("To_m"))

    if has("From_m") and has("To_m") and has("Lithology"):
        scores["geology"] = 6 + 3 * _kw(text, "geology") - 2 * (n_el >= 3)
    elif has("From_m") and has("To_m") and has("Lith_Code"):
        # v5.3: a log with a lithology CODE column only counts as geology when its name says so
        scores["geology"] = 2 + 3 * _kw(text, "geology") - 2 * (n_el >= 3)
    if has("From_m") and has("To_m") and (has("RQD") or has("Recovery")):
        scores["geotech"] = 6 + 3 * _kw(text, "geotech") - 2 * (n_el >= 3)

    table.kind_scores = scores
    if not scores:
        table.kind = "unknown"
        return table.kind
    kind = max(scores, key=lambda k: scores[k])
    if scores[kind] < 4:
        kind = "unknown"
    if kind == "collar" and _kw(text, "planned"):
        kind = "collar_planned"
    elif kind == "survey" and _kw(text, "planned"):
        kind = "survey_planned"  # a planned trajectory is never a downhole measurement
    table.kind = kind
    return kind
