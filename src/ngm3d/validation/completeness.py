"""Per-hole data completeness (DATA_COMPLETENESS output).

v4.6 adds the pXRF depth coverage of each hole: first / last measured depth, unique depths, the
expected spacing (only when most steps share one spacing), CANDIDATE missing depths and irregular
gaps, invalid readings, readings beyond end-of-hole, the collar elevation and its source, and the
3D placement. A missing measurement is never inferred from a change of spacing: a gap is a candidate
missing depth only when it is a whole multiple of the regular spacing AND the steps on both sides
have that spacing; any other unusual step is an irregular gap. A hole that has pXRF but cannot be
placed (no coordinates / elevation) is reported as such - never as missing pXRF."""

from __future__ import annotations

from collections import Counter

import pandas as pd

_MAX_LISTED = 30


def depth_spacing(depths, tol: float = 0.1, min_steps: int = 4, min_share: float = 0.6) -> dict:
    """Spacing analysis of one hole's measured depths (metres)."""
    d = sorted({round(float(x), 2) for x in depths})
    out = {"unique": len(d), "first": d[0] if d else None, "last": d[-1] if d else None, "expected": None,
           "regular_share": None, "candidate_missing": [], "irregular": []}
    steps = [round(b - a, 3) for a, b in zip(d, d[1:])]
    if len(steps) < min_steps:
        return out
    mode, _ = Counter(round(x / 0.05) * 0.05 for x in steps).most_common(1)[0]
    if mode <= 0:
        return out
    near = [abs(x - mode) <= tol * mode for x in steps]
    share = sum(near) / len(steps)
    out["regular_share"] = round(share, 2)
    if share < min_share:
        out["irregular"] = []  # no regular spacing: gaps are not judged at all
        return out
    s = round(mode, 3)
    out["expected"] = s
    for i, x in enumerate(steps):
        if near[i]:
            continue
        k = x / s
        before = i == 0 or near[i - 1]
        after = i == len(steps) - 1 or near[i + 1]
        if k >= 1.5 and abs(k - round(k)) <= tol and before and after and 0 < i < len(steps) - 1:
            out["candidate_missing"] += [round(d[i] + s * j, 2) for j in range(1, int(round(k)))]
        else:
            out["irregular"].append((d[i], d[i + 1]))
    return out


def completeness(collars: pd.DataFrame, surveys: pd.DataFrame, readings: pd.DataFrame,
                 trajectories: dict, areas: dict[str, tuple[str, str]]) -> pd.DataFrame:
    holes = sorted(set(collars["Hole_ID"]) | set(readings["Hole_ID"].dropna()))
    c = collars.set_index("Hole_ID") if len(collars) else pd.DataFrame()
    s_counts = surveys.groupby("Hole_ID").size() if len(surveys) else pd.Series(dtype=int)
    rows = []
    for h in holes:
        has_c = h in c.index
        g = readings[readings["Hole_ID"] == h]
        tr = trajectories.get(h)

        def has(col):
            return bool(has_c and pd.notna(c.loc[h, col]))

        missing = [x for x in ("Easting", "Northing", "Elevation", "Azimuth", "Dip", "Total_Depth") if not has(x)]
        issues = []
        if not has_c:
            issues.append("no collar")
        elif missing:
            issues.append("missing " + "/".join(missing))
        if not len(g):
            issues.append("no pXRF")
        if tr is not None and tr.method == "STRAIGHT_ASSUMED":
            issues.append("no downhole survey (straight assumed)")
        meas = g[(g["Validation_Status"] != "QC") & g["Depth_m"].notna()] if len(g) else g
        sp = depth_spacing(meas["Depth_m"]) if len(meas) else depth_spacing([])
        reasons = g["Exclusion_Reason"].fillna("") if len(g) and "Exclusion_Reason" in g.columns else pd.Series(dtype=str)
        z_src = (c.loc[h, "Elevation_Source"] if has_c and "Elevation_Source" in c.columns else None)
        mode = tr.coord_mode if tr else "NONE"
        placement = ("ABSOLUTE_3D" if mode == "ABSOLUTE" and tr is not None and tr.method != "NO_TRAJECTORY" else
                     "RELATIVE_ONLY" if mode == "RELATIVE" else "NOT_PLACED")
        gap = ("no pXRF measurements" if not len(g) else
               "pXRF measured; hole not placed (no collar coordinates)" if not (has("Easting") and has("Northing"))
               else "pXRF measured; no collar elevation (relative only)" if placement == "RELATIVE_ONLY" else "")
        rows.append({
            "Hole_ID": h,
            "Area": areas.get(h, ("", ""))[0],
            "Has_Collar": has_c,
            "Has_Easting": has("Easting"), "Has_Northing": has("Northing"), "Has_Elevation": has("Elevation"),
            "Has_Azimuth": has("Azimuth"), "Has_Dip": has("Dip"), "Has_Total_Depth": has("Total_Depth"),
            "Survey_Stations": int(s_counts.get(h, 0)),
            "Has_pXRF": bool(len(g)),
            "pXRF_Readings": int(len(g)),
            "Valid_Readings": int((g["Validation_Status"] == "VALID").sum()) if len(g) else 0,
            "Relative_Only_Readings": int((g["Validation_Status"] == "RELATIVE_ONLY").sum()) if len(g) else 0,
            "Excluded_Readings": int(g["Validation_Status"].isin(["EXCLUDED"]).sum()) if len(g) else 0,
            "QC_Readings": int((g["Validation_Status"] == "QC").sum()) if len(g) else 0,
            "Instruments": ", ".join(sorted(g["Instrument_Profile"].dropna().unique())) if len(g) else "",
            "Trajectory_Method": tr.method if tr else "NO_COLLAR",
            "Coordinate_Mode": tr.coord_mode if tr else "NONE",
            "Max_Reading_Depth": float(g["Depth_m"].max()) if len(g) and g["Depth_m"].notna().any() else None,
            "Total_Depth": float(c.loc[h, "Total_Depth"]) if has("Total_Depth") else None,
            "In_3D_Model": bool(tr is not None and tr.coord_mode == "ABSOLUTE" and tr.method != "NO_TRAJECTORY"),
            # v4.6 depth coverage (pXRF) and placement
            "First_Depth": sp["first"], "Last_Depth": sp["last"], "Unique_Depths": sp["unique"],
            "Expected_Spacing_m": sp["expected"],
            "Candidate_Missing_Depths": len(sp["candidate_missing"]),
            "Candidate_Missing_List": ", ".join(f"{x:g}" for x in sp["candidate_missing"][:_MAX_LISTED]),
            "Irregular_Gaps": len(sp["irregular"]),
            "Irregular_Gap_List": ", ".join(f"{a:g}-{b:g}" for a, b in sp["irregular"][:_MAX_LISTED]),
            "Invalid_Readings": int((reasons != "").sum()) if len(reasons) else 0,
            "Beyond_EOH_Readings": int((reasons == "DEPTH_GT_EOH").sum()) if len(reasons) else 0,
            "Collar_Elevation": float(c.loc[h, "Elevation"]) if has("Elevation") else None,
            "Elevation_Source": z_src if isinstance(z_src, str) and has("Elevation") else "",
            "Placement": placement,
            "Data_Gap": gap,
            "Issues": "; ".join(issues),
        })
    return pd.DataFrame(rows)
