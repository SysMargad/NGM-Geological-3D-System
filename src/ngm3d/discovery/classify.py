"""Classify detected tables by combining column roles, content and file/sheet names.

Kinds: collar, collar_planned, survey, pxrf, assay, geology, geotech, unknown.
"""

from __future__ import annotations

import re

from ..models import RawTable
from ..parsers.sample_id import canon_hole_id

KW = {
    "collar": r"collar|coordinates|hole ?location|координат|байршил|drillhole ?database|drilling ?database",
    "planned": r"\bplan(ned)?\b|design|proposed|төлөвлөгөө|төсөл",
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


def classify_table(table: RawTable) -> str:
    roles = set(table.column_map.values())
    n_el = len(table.value_elements())
    text = " ".join([table.source.path, table.source.name, table.sheet or ""] + table.preamble[:3]).lower()
    has = roles.__contains__
    rph = _rows_per_hole(table)
    scores: dict[str, float] = {}

    if has("Hole_ID") and has("Easting") and has("Northing"):
        s = 6 + sum(has(c) for c in ("Elevation", "Azimuth", "Dip", "Total_Depth")) + 3 * _kw(text, "collar")
        s -= 3 * (n_el >= 3) + 2 * (has("From_m") and has("To_m")) + 2 * (rph > 3)
        scores["collar"] = s

    if has("Hole_ID") and (has("Depth_m") or has("From_m")) and (has("Azimuth") or has("Dip")) and not has("Easting"):
        s = 5 + 2 * (has("Azimuth") and has("Dip")) + 4 * _kw(text, "survey") + 2 * (rph > 1.5)
        s -= 4 * (n_el >= 3)
        scores["survey"] = s

    if n_el >= 2:
        s = 2 * min(n_el, 6) + 4 * _kw(text, "pxrf") + (has("Sample_ID") or has("Measurement_ID"))
        s += 2 * bool(table.instrument_profile and table.instrument_profile != "generic")
        s -= 4 * _kw(text, "assay") * (not _kw(text, "pxrf"))
        scores["pxrf"] = s
        if _kw(text, "assay") and not _kw(text, "pxrf"):
            scores["assay"] = 2 * min(n_el, 6) + 5 + 2 * (has("From_m") and has("To_m"))

    if has("From_m") and has("To_m") and has("Lithology"):
        scores["geology"] = 6 + 3 * _kw(text, "geology") - 2 * (n_el >= 3)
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
    table.kind = kind
    return kind
