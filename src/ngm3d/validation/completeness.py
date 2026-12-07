"""Per-hole data completeness (DATA_COMPLETENESS output)."""

from __future__ import annotations

import pandas as pd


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
            "Issues": "; ".join(issues),
        })
    return pd.DataFrame(rows)
