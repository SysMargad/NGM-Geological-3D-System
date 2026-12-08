"""Collar normalisation with X/Y order verification."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .. import config
from ..models import Issue, RawTable
from ..parsers.sample_id import canon_hole_id
from ..parsers.values import parse_number
from .overrides import Overrides

COLLAR_COLUMNS = ["Hole_ID", "Hole_ID_Source", "Area", "Easting", "Northing", "Elevation", "Azimuth", "Dip",
                  "Total_Depth", "Elevation_Source", "XY_Check", "CRS_Text", "Source_File_ID",
                  "Source_File_Name", "Source_Sheet", "Source_Row", "Source_Modified"]


def _in(v: float, rng) -> bool:
    return v is not None and not math.isnan(v) and rng[0] <= v <= rng[1]


def _xy_check(table: RawTable, e: np.ndarray, n: np.ndarray, ov: Overrides) -> tuple[str, bool]:
    """Return (status, swap)."""
    if ov.xy_confirmed:
        return "CONFIRMED_BY_USER", False
    rng = config.aliases().get("coordinate_checks", {})
    e_rng, n_rng = rng.get("easting_range", [1e5, 1e6]), rng.get("northing_range", [1e6, 1e7])
    e_ok, n_ok = e[~np.isnan(e)], n[~np.isnan(n)]
    if len(e_ok) == 0 or len(n_ok) == 0:
        return "NO_COORDINATES", False
    me, mn = float(np.median(np.abs(e_ok))), float(np.median(np.abs(n_ok)))
    e_col, n_col = table.std_col("Easting"), table.std_col("Northing")
    weak = table.column_strength.get(e_col) == "weak" and table.column_strength.get(n_col) == "weak"
    if _in(me, e_rng) and _in(mn, n_rng):
        return ("VERIFIED_MAGNITUDE" if weak else "VERIFIED_LABEL_AND_MAGNITUDE"), False
    if _in(me, n_rng) and _in(mn, e_rng):
        if weak:
            return "SWAPPED_BY_MAGNITUDE", True
        return "LABEL_MAGNITUDE_CONFLICT", False
    return "UNVERIFIED_GRID", False


def normalize_collars(tables: list[RawTable], ov: Overrides) -> tuple[pd.DataFrame, list[Issue]]:
    issues: list[Issue] = []
    rows: list[dict] = []
    for t in tables:
        t.apply_column_map(ov.column_map_for(t.source))  # no-op when discovery already applied it
        f = t.frame

        def col(std):
            src = t.std_col(std)
            return f[src] if src is not None else pd.Series([None] * len(f), index=f.index)

        dc = "decimal_comma" in t.notes
        e = np.array([parse_number(v, dc) if parse_number(v, dc) is not None else np.nan for v in col("Easting")],
                     dtype=float)
        n = np.array([parse_number(v, dc) if parse_number(v, dc) is not None else np.nan for v in col("Northing")],
                     dtype=float)
        status, swap = _xy_check(t, e, n, ov)
        if swap:
            e, n = n, e
            issues.append(Issue("WARNING", "XY_SWAPPED_BY_MAGNITUDE",
                                "Columns labelled X/Y were swapped: X values are northing-sized and Y values "
                                "easting-sized. Confirm the coordinate order in the schema mapping.",
                                source=t.label))
        elif status in ("LABEL_MAGNITUDE_CONFLICT", "UNVERIFIED_GRID"):
            issues.append(Issue("WARNING", f"XY_{status}",
                                "Coordinate order could not be verified from magnitudes; confirm the mapping "
                                "(schema mapping: coordinate order / column roles).", source=t.label))
        holes, areas, crs = col("Hole_ID"), col("Area"), col("CRS")
        z, az, dip, td = col("Elevation"), col("Azimuth"), col("Dip"), col("Total_Depth")
        rank = 0 if "collar_register" in t.notes else 1 if "collar_survey" in t.notes else 2
        for i in range(len(f)):
            hid = canon_hole_id(holes.iloc[i])
            if not hid:
                continue
            ev, nv = e[i], n[i]
            zero_xy = (ev == 0 or nv == 0)
            rows.append({
                "Hole_ID": hid,
                "Hole_ID_Source": str(holes.iloc[i]).strip(),
                "Area": (str(areas.iloc[i]).strip() or None) if areas.iloc[i] is not None else None,
                "Easting": np.nan if zero_xy else ev,
                "Northing": np.nan if zero_xy else nv,
                "Elevation": parse_number(z.iloc[i], dc),
                "Azimuth": parse_number(az.iloc[i], dc),
                "Dip": parse_number(dip.iloc[i], dc),
                "Total_Depth": parse_number(td.iloc[i], dc),
                "Elevation_Source": None,
                "XY_Check": status,
                "CRS_Text": (str(crs.iloc[i]).strip() or None) if crs.iloc[i] is not None else None,
                "Source_File_ID": t.source.file_id,
                "Source_File_Name": t.source.full_path,
                "Source_Sheet": t.sheet,
                "Source_Row": int(f["__row__"].iloc[i]),
                "Source_Modified": t.source.modified_time or "",
                "_rank": rank,
            })
            if zero_xy:
                issues.append(Issue("ERROR", "INVALID_COORDINATES", "Collar easting/northing is 0",
                                    hole_id=hid, source=t.label))
    if not rows:
        return pd.DataFrame(columns=COLLAR_COLUMNS), issues

    df = pd.DataFrame(rows)
    df["Elevation_Source"] = np.where(df["Elevation"].notna(), "SURVEY_MEASURED", None)
    # Resolve duplicates: identical -> keep one; conflicting -> the collar register wins, then a
    # measured collar survey file, then the most recent source - always flagged.
    out = []
    dup: dict[str, dict] = {}  # hole -> {"records", "files", "spellings", "conflict"} (Duplicate IDs audit)
    key_cols = ["Easting", "Northing", "Elevation", "Azimuth", "Dip", "Total_Depth"]
    for hid, g in df.groupby("Hole_ID", sort=True):
        if len(g) == 1:
            out.append(g.iloc[0].drop(labels=["_rank"]))
            continue
        vals = g[key_cols].astype(float).round(2)
        distinct = vals.drop_duplicates()
        g_sorted = g.assign(_n=g[key_cols].notna().sum(axis=1)).sort_values(
            ["_rank", "Source_Modified", "_n"], ascending=[True, False, False])
        best = g_sorted.iloc[0].drop(labels=["_n", "_rank"])
        why = {0: "collar register", 1: "measured collar survey"}.get(int(g_sorted.iloc[0]["_rank"]), "most recent")
        conflict_cols = [c for c in key_cols if vals[c].dropna().nunique() > 1] if len(distinct) > 1 else []
        dup[hid] = {"records": int(len(g)), "files": int(g["Source_File_ID"].nunique()),
                    "spellings": sorted({str(s) for s in g["Hole_ID_Source"]})[:5], "conflict": conflict_cols}
        if len(distinct) > 1:
            # A value is a conflict only if two sources give different non-empty numbers.
            if conflict_cols:
                issues.append(Issue("WARNING", "COLLAR_CONFLICT",
                                    f"{len(g)} collar records disagree on {', '.join(conflict_cols)}; "
                                    f"using {best['Source_File_Name']} ({why}).", hole_id=hid))
            # Fill gaps of the chosen record from the other records (no conflict on those fields).
            for c in key_cols:
                if pd.isna(best[c]) and vals[c].dropna().nunique() == 1:
                    best[c] = g[c].dropna().iloc[0]
        out.append(best)
    res = pd.DataFrame(out).reset_index(drop=True)
    for c in COLLAR_COLUMNS:
        if c not in res.columns:
            res[c] = None
    for c in key_cols:
        res[c] = pd.to_numeric(res[c], errors="coerce")
    res["Source_Row"] = res["Source_Row"].astype("Int64")
    res = res[COLLAR_COLUMNS].copy()
    res.attrs["duplicates"] = dup

    for _, r in res.iterrows():
        missing = [c for c in config.qaqc()["completeness"]["required_collar_fields"] if pd.isna(r[c])]
        if missing:
            issues.append(Issue("WARNING", "COLLAR_INCOMPLETE", f"Missing: {', '.join(missing)}",
                                hole_id=r["Hole_ID"]))
        if pd.notna(r["Azimuth"]) and not (0 <= r["Azimuth"] <= 360):
            issues.append(Issue("ERROR", "AZIMUTH_OUT_OF_RANGE", f"Azimuth {r['Azimuth']}", hole_id=r["Hole_ID"]))
        if pd.notna(r["Dip"]) and not (-90 <= r["Dip"] <= 90):
            issues.append(Issue("ERROR", "DIP_OUT_OF_RANGE", f"Dip {r['Dip']}", hole_id=r["Hole_ID"]))
    return res, issues
