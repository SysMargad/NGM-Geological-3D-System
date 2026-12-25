"""Interactive 3D model payload + model config for the standard template NGM-3D-v1.

The payload is built from the standard in-memory tables of one processing run and is
served only to the session that produced it. It is never written to disk.
"""

from __future__ import annotations

import gzip
import io
import json
import math
from typing import Any

import numpy as np
import pandas as pd

from .. import TEMPLATE_ID, config
from ..normalization.lithology import lithology_block
from ..parsers.values import unit_factor

PAYLOAD_SCHEMA = 1


def _num(v, nd: int = 3):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def _sig(v, digits: int = 6):
    f = _num(v, 12)
    if f is None or f == 0:
        return f
    return round(f, digits - int(math.floor(math.log10(abs(f)))) - 1)


def _txt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = str(v)
    return s if s and s.lower() != "nan" else None


def _index(values) -> tuple[list[str], dict[str, int]]:
    uniq = sorted({str(v) for v in values if _txt(v) is not None})
    return uniq, {v: i for i, v in enumerate(uniq)}


def build_payload(tables: dict[str, pd.DataFrame], meta: dict[str, Any]) -> dict[str, Any]:
    collars = tables["collar"]
    coords = tables["pxrf_3d_coordinates"]
    values = tables["pxrf_values"]
    traces = tables["traces"]
    stats = tables["pxrf_statistics"]
    comp = tables["completeness"]
    audit = tables.get("audit")
    if audit is None:
        audit = pd.DataFrame(columns=["Hole_ID", "Included_Absolute_3D", "Relative_Preview_Only", "Exclusion_Reason"])
    incl = {h: ("abs" if a else "rel" if r else "none") for h, a, r in
            zip(audit["Hole_ID"], audit["Included_Absolute_3D"], audit["Relative_Preview_Only"])}
    why = dict(zip(audit["Hole_ID"], audit["Exclusion_Reason"]))

    located = coords[coords["Easting"].notna() & coords["Northing"].notna()].reset_index(drop=True)
    ccols = [c for c in ["Hole_ID", "Easting", "Northing", "Elevation", "Azimuth", "Dip", "Total_Depth", "Elevation_Source"]
             if c in collars.columns]
    holes_df = comp.merge(collars[ccols],
                          on="Hole_ID", how="left", suffixes=("", "_c"))
    hole_ids = holes_df["Hole_ID"].tolist()
    hidx = {h: i for i, h in enumerate(hole_ids)}
    areas, aidx = _index(holes_df["Area"])
    insts, iidx = _index(located["Instrument_Profile"])
    meths, midx = _index(located["Measurement_Method"])
    beams, bidx = _index(located["Beam_Status"])
    states, sidx = _index(located["Validation_Status"])
    reasons, ridx = _index(located["Exclusion_Reason"])
    srcs, srcidx = _index(located["Source_File_Name"])

    holes = []
    for _, h in holes_df.iterrows():
        holes.append({"id": h["Hole_ID"], "area": aidx.get(_txt(h["Area"]) or "", None),
                      "e": _num(h["Easting"]), "n": _num(h["Northing"]), "z": _num(h["Elevation"]),
                      "az": _num(h["Azimuth"], 2), "dip": _num(h["Dip"], 2), "eoh": _num(h["Total_Depth"], 2),
                      "method": h["Trajectory_Method"], "mode": h["Coordinate_Mode"],
                      "stations": int(h["Survey_Stations"]), "n_readings": int(h["pXRF_Readings"]),
                      "n_valid": int(h["Valid_Readings"]), "issues": _txt(h["Issues"]) or "",
                      "incl": incl.get(h["Hole_ID"], "none"), "why": _txt(why.get(h["Hole_ID"])) or "",
                      "zsrc": (_txt(h.get("Elevation_Source")) or "") if pd.notna(h.get("Elevation")) else ""})

    tr = traces.sort_values(["Hole_ID", "Depth_m"]) if len(traces) else traces
    trace_block = {
        "hole": [hidx[h] for h in tr["Hole_ID"]] if len(tr) else [],
        "depth": [_num(x, 2) for x in tr["Depth_m"]] if len(tr) else [],
        "e": [_num(x) for x in tr["Easting"]] if len(tr) else [],
        "n": [_num(x) for x in tr["Northing"]] if len(tr) else [],
        "z": [_num(x) for x in tr["Elevation"]] if len(tr) else [],
        "rz": [_num(x) for x in tr["Rel_Elevation"]] if len(tr) else [],
    }

    uid_pos = {u: i for i, u in enumerate(located["Reading_UID"])}
    readings_block = {
        "hole": [hidx.get(h, -1) for h in located["Hole_ID"]],
        "depth": [_num(x, 3) for x in located["Depth_m"]],
        "from": [_num(x, 3) for x in located["Depth_From"]],
        "to": [_num(x, 3) for x in located["Depth_To"]],
        "e": [_num(x) for x in located["Easting"]],
        "n": [_num(x) for x in located["Northing"]],
        "z": [_num(x) for x in located["Elevation"]],
        "rz": [_num(x) for x in located["Rel_Elevation"]],
        "status": [sidx.get(_txt(x) or "", -1) for x in located["Validation_Status"]],
        "reason": [ridx.get(_txt(x) or "", -1) for x in located["Exclusion_Reason"]],
        "inst": [iidx.get(_txt(x) or "", -1) for x in located["Instrument_Profile"]],
        "method": [midx.get(_txt(x) or "", -1) for x in located["Measurement_Method"]],
        "beam": [bidx.get(_txt(x) or "", -1) for x in located["Beam_Status"]],
        "repeat": [_txt(x) or "" for x in located["Repeat_Flag"]],
        "sample": [_txt(x) for x in located["Sample_ID"]],
        "mid": [_txt(x) for x in located["Measurement_ID"]],
        "src": [srcidx.get(_txt(x) or "", -1) for x in located["Source_File_Name"]],
        "row": [int(x) if pd.notna(x) else None for x in located["Source_Row"]],
        "sheet": [_txt(x) for x in located["Source_Sheet"]],
    }

    n = len(located)
    vals = values[values["Reading_UID"].isin(uid_pos)]
    order = stats[stats["Group_Type"] == "ALL"] if len(stats) else pd.DataFrame(columns=["Element"])
    elements_meta = []
    value_block: dict[str, list] = {}
    lod_block: dict[str, list] = {}
    # v5.2: the original unit of each value (assay-bar hover: original and normalised value). One list of
    # units per element; a per-reading unit code only for an element read in more than one unit.
    unit_block: dict[str, list] = {}
    has_units = "Original_Unit" in vals.columns
    for _, s in order.iterrows():
        el = s["Element"]
        g = vals[vals["Element"] == el]
        arr: list = [None] * n
        lod: list[int] = []
        for uid, st, ppm in zip(g["Reading_UID"], g["Validation_Status"], g["Normalized_Value_ppm"]):
            i = uid_pos[uid]
            if st in ("VALID", "RELATIVE_ONLY"):
                arr[i] = _sig(ppm)
            elif st == "BELOW_LOD":
                lod.append(i)
        if s["Valid_Count"] == 0 and not lod:
            continue
        value_block[el] = arr
        lod_block[el] = sorted(lod)
        units: list[str] = []
        if has_units and len(g):
            ucol = g["Original_Unit"].astype(str)
            units = sorted(set(ucol))
            if len(units) > 1:
                code = {u: k for k, u in enumerate(units)}
                ub: list = [None] * n
                for uid, u in zip(g["Reading_UID"], ucol):
                    ub[uid_pos[uid]] = code[u]
                unit_block[el] = ub
            del ucol
        elements_meta.append({"id": el, "type": s["Analyte_Type"], "valid": int(s["Valid_Count"]),
                              "lod": int(s["LOD_Count"]), "min": _sig(s["Min"]), "max": _sig(s["Max"]),
                              "median": _sig(s["Median"]), "p90": _sig(s.get("P90")), "p95": _sig(s.get("P95")),
                              "p99": _sig(s.get("P99")), "units": units,
                              "unit_factors": [unit_factor(u) for u in units]})

    stats_records = json.loads(stats.to_json(orient="records")) if len(stats) else []
    # v5.3 lithology of the geological logs: legend + compact intervals of the holes in the model
    lith_block = lithology_block(tables.get("lithology"), list(tables.get("lithology_report") or []), hidx,
                                 config.visualization().get("lithology") or {})
    return {
        "template": TEMPLATE_ID,
        "schema": PAYLOAD_SCHEMA,
        "dataset": meta,
        "areas": areas, "instruments": insts, "methods": meths, "beams": beams,
        "statuses": states, "reasons": reasons, "sources": srcs,
        "elements": elements_meta,
        "holes": holes,
        "traces": trace_block,
        "readings": readings_block,
        "values": value_block,
        "lod": lod_block,
        "units": unit_block,
        "lithology": lith_block,
        "stats": stats_records,
        "completeness": json.loads(comp.to_json(orient="records")) if len(comp) else [],
        "audit": audit_records(audit),
    }


def audit_records(audit: pd.DataFrame | None) -> list[dict[str, Any]]:
    """The drillhole inclusion audit as JSON records (NaN -> null)."""
    return json.loads(audit.to_json(orient="records")) if audit is not None and len(audit) else []


def model_config(payload: dict[str, Any], payload_sha256: str) -> dict[str, Any]:
    vis = config.visualization()
    elements = payload["elements"]
    default_el = elements[0]["id"] if elements else None
    return {
        "template_id": TEMPLATE_ID,
        "template_version": vis.get("template_id", TEMPLATE_ID),
        "engine_version": config.engine_version(),
        "source_name": payload["dataset"].get("source_name"),
        "processed_at": payload["dataset"].get("processed_at"),
        "payload": "api/model",
        "payload_sha256": payload_sha256,
        "default_element": default_el,
        "elements": [e["id"] for e in elements],
        "anomaly_thresholds_ppm": {e["id"]: e["p95"] for e in elements},
        "anomaly_threshold_note": "pXRF anomaly threshold (P95 of valid readings) - NOT an economic cut-off grade",
        "defaults": vis.get("defaults", {}),
        "display_modes": vis.get("display_modes", []),
        "theme": vis.get("theme", {}),
        "performance": vis.get("performance", {}),
        "crs": payload["dataset"].get("crs"),
    }


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _write_json(out, obj: Any, depth: int) -> None:
    """The JSON of `obj` written piece by piece (top-level and second-level members separately), so the
    whole document never exists as one string: the same text as json.dumps(obj) with these settings."""
    if depth < 2 and isinstance(obj, dict) and obj and all(isinstance(k, str) for k in obj):
        out.write(b"{")
        for i, (k, v) in enumerate(obj.items()):
            out.write((b"," if i else b"") + _dumps(k) + b":")
            _write_json(out, v, depth + 1)
        out.write(b"}")
    else:
        out.write(_dumps(obj))


def encode_payload(payload: dict[str, Any]) -> bytes:
    """Compact gzip JSON (in memory) as sent to the browser. v4.8: streamed into the compressor member
    by member - the v4.7 full JSON string and its byte copy (~2 x the text size) are never made."""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz:
        _write_json(gz, payload, 0)
    return buf.getvalue()


def decode_payload(data: bytes) -> dict[str, Any]:
    return json.loads(gzip.decompress(data).decode("utf-8"))


def correlation_log10(payload: dict[str, Any], elements: list[str]) -> np.ndarray:
    """Pearson correlation on log10 values (helper used by tests; the viewer computes the same)."""
    n = len(elements)
    m = np.full((n, n), np.nan)
    arrs = [np.array([np.nan if v is None or v <= 0 else math.log10(v) for v in payload["values"][e]])
            for e in elements]
    for i in range(n):
        for j in range(n):
            ok = ~np.isnan(arrs[i]) & ~np.isnan(arrs[j])
            if ok.sum() > 2:
                m[i, j] = np.corrcoef(arrs[i][ok], arrs[j][ok])[0, 1]
    return m
