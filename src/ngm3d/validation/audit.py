"""Drillhole inclusion audit: every hole the source mentions, and exactly why it is or is not
drawn. A hole is never dropped silently.

A hole is *discovered* when it appears in a collar table, a pXRF table (also as an unmatched
hole-like ID), a survey table, or a file/folder name of the source (same ID shape and prefix as
holes found in the data). For each discovered hole the audit states which inputs were found and
whether the hole is drawn:

    Included_Absolute_3D    collar E/N/Z + orientation (survey or azimuth/dip) + a drawable
                            length (EOH, or the deepest pXRF reading)
    Relative_Preview_Only   the same, but without collar elevation: shown only in the
                            relative preview (Z = depth below collar); Z is never invented
    otherwise               excluded, with the reasons below

Exclusion reasons (stable codes, also used by the dashboard):
    missing_collar_coordinates  no collar row, or easting/northing missing/invalid
    missing_elevation           collar Z missing (not in absolute 3D; relative preview only)
    missing_azimuth             no downhole survey and no collar azimuth
    missing_dip                 no downhole survey and no collar dip
    missing_eoh                 no end-of-hole depth and no reading depth: nothing to draw
    invalid_depths_only         pXRF readings exist but none has a usable depth
    no_valid_pxrf_measurements  no pXRF reading, or none passed QA/QC
    filtered_out_by_ui          excluded by the hole filter entered in the dashboard
    planned_hole_only           only in a planned/design collar table (not drilled)

Elevation_Source: SURVEY_MEASURED (collar table), DEM_DERIVED (project DEM, verified against
measured collars - see terrain), DTM:<file> (user-confirmed ASCII DTM) or empty. A measured
elevation is never replaced; its difference to the DEM is reported (DEM_Discrepancy_m).
Hole_Status: DRILLED_WITH_PXRF, DRILLED_NO_PXRF, PXRF_ONLY_NO_COLLAR (an ID the collar table
does not know - check for a typo), PLANNED_NOT_DRILLED, MENTIONED_ONLY.
"""

from __future__ import annotations

from typing import Any, Iterable

import pandas as pd

from ..parsers.sample_id import _GENERIC_HOLE_RE, SampleIdParser, canon_hole_id, hole_prefix

REASONS = ("filtered_out_by_ui", "planned_hole_only", "missing_collar_coordinates", "missing_elevation",
           "missing_azimuth", "missing_dip", "missing_eoh", "invalid_depths_only", "no_valid_pxrf_measurements")
NOTES = ("eoh_unknown_trace_to_deepest_reading", "straight_trajectory_assumed", "elevation_dem_derived",
         "dem_vertical_not_verified", "id_not_in_collar_table")
_DEPTH_REASONS = {"UNKNOWN_DEPTH", "NEGATIVE_DEPTH", "DEPTH_GT_EOH"}
AUDIT_COLUMNS = ["Hole_ID", "Area", "Discovered_From", "pXRF_File_Found", "Collar_Easting_Found",
                 "Collar_Northing_Found", "Collar_Elevation_Found", "Azimuth_Found", "Dip_Found", "EOH_Found",
                 "Downhole_Survey_Found", "Included_Absolute_3D", "Relative_Preview_Only", "Exclusion_Reason",
                 "Notes", "Hole_Status", "Possible_Typo_Of", "pXRF_Readings", "Valid_Readings", "Trajectory_Method",
                 "Coordinate_Mode", "Easting", "Northing", "Elevation", "Elevation_Source", "Measured_Elevation",
                 "DEM_Elevation", "DEM_Discrepancy_m", "DEM_File", "DEM_Vertical_Status"]


def _near_ids(h: str, known: set[str]) -> list[str]:
    """Known IDs one edit (substitution, insertion, deletion, adjacent swap) away from h."""
    def one_edit(a: str, b: str) -> bool:
        if a == b or abs(len(a) - len(b)) > 1:
            return False
        if len(a) == len(b):
            diff = [i for i in range(len(a)) if a[i] != b[i]]
            return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                      and a[diff[1]] == b[diff[0]])
        s, t = (a, b) if len(a) < len(b) else (b, a)
        return any(t[:i] + t[i + 1:] == s for i in range(len(t)))
    return sorted(k for k in known if k != h and one_edit(h, k))


def holes_in_paths(paths: Iterable[str], known: Iterable[str]) -> set[str]:
    """Hole IDs named in file/folder paths: known IDs, plus hole-like tokens that have the same
    letter prefix and shape as a known hole (e.g. a per-hole folder with logs but no data)."""
    known = {h for h in known if h}
    if not known:
        return set()
    parser = SampleIdParser(known)
    prefixes = {hole_prefix(h) for h in known} - {""}
    found: set[str] = set()
    for p in paths:
        found.update(parser.find_holes(p))
        for m in _GENERIC_HOLE_RE.finditer(p or ""):
            cand = canon_hole_id(m.group(0))
            if cand and hole_prefix(cand) in prefixes and parser.is_hole_like(cand):
                found.add(cand)
    return found


def _num_ok(v: Any) -> bool:
    try:
        return v is not None and not pd.isna(v)
    except (TypeError, ValueError):
        return False


def hole_audit(*, discovered: dict[str, set[str]], filtered_out: set[str], collars_all: pd.DataFrame,
               surveys_all: pd.DataFrame, readings: pd.DataFrame, pxrf_found: set[str],
               trajectories: dict, traces: pd.DataFrame, areas: dict[str, tuple[str, str]],
               collars_final: pd.DataFrame | None = None, dem_samples: dict[str, dict] | None = None,
               planned: set[str] | None = None) -> pd.DataFrame:
    """One row per discovered hole (see module docstring). `readings` are the located readings of
    the processed holes (unmatched hole-like IDs in Hole_Candidate); `pxrf_found` are the holes
    named by any pXRF table (before the hole filter) or by a pXRF file's name."""
    collar = collars_all.drop_duplicates("Hole_ID").set_index("Hole_ID") if len(collars_all) else pd.DataFrame()
    final = (collars_final.drop_duplicates("Hole_ID").set_index("Hole_ID")
             if collars_final is not None and len(collars_final) else pd.DataFrame())
    dem_samples = dem_samples or {}
    planned = planned or set()
    known_collars = set(collar.index)
    stations = surveys_all.groupby("Hole_ID").size().to_dict() if len(surveys_all) else {}
    drawn = set(traces["Hole_ID"]) if len(traces) else set()
    if len(readings):
        owner = readings["Hole_ID"].where(readings["Hole_ID"].notna(), readings["Hole_Candidate"])
        r = readings.assign(_owner=owner)
        r = r[r["_owner"].notna() & (r["Validation_Status"] != "QC")]
        groups = {h: g for h, g in r.groupby("_owner")}
    else:
        groups = {}

    rows = []
    for h in sorted(discovered):
        c = collar.loc[h] if h in collar.index else None
        has = {k: bool(c is not None and _num_ok(c.get(k))) for k in
               ("Easting", "Northing", "Elevation", "Azimuth", "Dip", "Total_Depth")}
        fc = final.loc[h] if h in final.index else None
        z_used = float(fc["Elevation"]) if fc is not None and _num_ok(fc.get("Elevation")) else None
        z_src = (fc.get("Elevation_Source") or "") if fc is not None and z_used is not None else ""
        if z_src in ("COLLAR",):
            z_src = "SURVEY_MEASURED"
        sample = dem_samples.get(h) or {}
        g = groups.get(h)
        n_read = int(len(g)) if g is not None else 0
        n_valid = int(g["Validation_Status"].isin(["VALID", "RELATIVE_ONLY"]).sum()) if g is not None else 0
        tr = trajectories.get(h)
        mode = tr.coord_mode if tr is not None else "NONE"
        method = tr.method if tr is not None else "NO_COLLAR"
        blocking: list[str] = []
        notes: list[str] = []
        pxrf: list[str] = []
        included_abs = rel_only = False
        if h in filtered_out:
            blocking.append("filtered_out_by_ui")
        else:
            if c is None and h in planned:
                blocking.append("planned_hole_only")
            elif not (has["Easting"] and has["Northing"]) or mode == "NONE":
                blocking.append("missing_collar_coordinates")
            else:
                if z_used is None:
                    blocking.append("missing_elevation")
                    if sample:
                        notes.append("dem_vertical_not_verified")
                elif z_src == "DEM_DERIVED":
                    notes.append("elevation_dem_derived")
                if tr is not None and tr.method == "NO_TRAJECTORY":
                    if not has["Azimuth"]:
                        blocking.append("missing_azimuth")
                    if not has["Dip"]:
                        blocking.append("missing_dip")
                elif h not in drawn:
                    blocking.append("missing_eoh")
            if n_read == 0:
                pxrf.append("no_valid_pxrf_measurements")
            elif n_valid == 0:
                bad = set(g.loc[g["Exclusion_Reason"] != "", "Exclusion_Reason"])
                pxrf.append("invalid_depths_only" if bad and bad <= _DEPTH_REASONS else "no_valid_pxrf_measurements")
            if h in drawn:
                included_abs = mode == "ABSOLUTE"
                rel_only = mode == "RELATIVE"
                if not has["Total_Depth"]:
                    notes.append("eoh_unknown_trace_to_deepest_reading")
                if method == "STRAIGHT_ASSUMED":
                    notes.append("straight_trajectory_assumed")
        shown = included_abs or rel_only
        if c is None and n_read:
            notes.append("id_not_in_collar_table")
        excl = blocking + ([] if shown else pxrf)
        if "planned_hole_only" in blocking:
            excl = blocking
        notes = (pxrf if shown else []) + notes
        status = ("PLANNED_NOT_DRILLED" if c is None and h in planned and not n_read else
                  "PXRF_ONLY_NO_COLLAR" if c is None and n_read else
                  "DRILLED_WITH_PXRF" if c is not None and n_read else
                  "DRILLED_NO_PXRF" if c is not None else "MENTIONED_ONLY")
        rows.append({
            "Hole_ID": h,
            "Area": areas.get(h, ("", ""))[0],
            "Discovered_From": ", ".join(sorted(discovered[h])),
            "pXRF_File_Found": bool(n_read or h in pxrf_found),
            "Collar_Easting_Found": has["Easting"], "Collar_Northing_Found": has["Northing"],
            "Collar_Elevation_Found": has["Elevation"], "Azimuth_Found": has["Azimuth"], "Dip_Found": has["Dip"],
            "EOH_Found": has["Total_Depth"], "Downhole_Survey_Found": bool(stations.get(h, 0)),
            "Included_Absolute_3D": included_abs, "Relative_Preview_Only": rel_only,
            "Exclusion_Reason": "; ".join(sorted(set(excl), key=REASONS.index)),
            "Notes": "; ".join(dict.fromkeys(notes)),
            "Hole_Status": status,
            "Possible_Typo_Of": ", ".join(_near_ids(h, known_collars)) if c is None and h not in planned else "",
            "pXRF_Readings": n_read, "Valid_Readings": n_valid,
            "Trajectory_Method": method, "Coordinate_Mode": mode,
            "Easting": float(c["Easting"]) if has["Easting"] else None,
            "Northing": float(c["Northing"]) if has["Northing"] else None,
            "Elevation": z_used,
            "Elevation_Source": z_src,
            "Measured_Elevation": float(c["Elevation"]) if has["Elevation"] else None,
            "DEM_Elevation": sample.get("dem_z"),
            "DEM_Discrepancy_m": sample.get("dz_m"),
            "DEM_File": sample.get("file", ""),
            "DEM_Vertical_Status": sample.get("vertical_status", ""),
        })
    return pd.DataFrame(rows, columns=AUDIT_COLUMNS)


def audit_summary(audit: pd.DataFrame) -> dict[str, Any]:
    n = int(len(audit))
    absolute = int(audit["Included_Absolute_3D"].sum()) if n else 0
    relative = int(audit["Relative_Preview_Only"].sum()) if n else 0
    by_reason = {k: 0 for k in REASONS}
    for v in (audit["Exclusion_Reason"] if n else []):
        for code in filter(None, (x.strip() for x in str(v).split(";"))):
            by_reason[code] = by_reason.get(code, 0) + 1
    return {"holes_discovered": n, "holes_absolute_3d": absolute, "holes_relative_only": relative,
            "holes_excluded": n - absolute - relative,
            "holes_filtered_out": by_reason.get("filtered_out_by_ui", 0),
            "holes_by_exclusion_reason": {k: v for k, v in by_reason.items() if v}}
