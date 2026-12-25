"""Downhole survey and interval tables (geology, geotechnical)."""

from __future__ import annotations

import pandas as pd

from ..models import Issue, RawTable
from ..parsers.sample_id import SampleIdParser, canon_hole_id
from ..parsers.values import parse_number

SURVEY_COLUMNS = ["Hole_ID", "Depth_m", "Azimuth", "Dip", "Source_File_ID", "Source_File_Name", "Source_Sheet",
                  "Source_Row"]


def _file_hole(t: RawTable, parser: SampleIdParser) -> str | None:
    holes = parser.find_holes(t.source.full_path + " " + (t.sheet or ""))
    return holes[0] if len(holes) == 1 else None


def normalize_surveys(tables: list[RawTable], parser: SampleIdParser) -> tuple[pd.DataFrame, list[Issue]]:
    issues: list[Issue] = []
    rows = []
    for t in tables:
        f = t.frame
        hcol, dcol = t.std_col("Hole_ID"), t.std_col("Depth_m") or t.std_col("From_m")
        acol, pcol = t.std_col("Azimuth"), t.std_col("Dip")
        dc = "decimal_comma" in t.notes
        fallback = _file_hole(t, parser)
        for i in range(len(f)):
            hid = canon_hole_id(f[hcol].iloc[i]) if hcol else fallback
            depth = parse_number(f[dcol].iloc[i], dc) if dcol else None
            if not hid or depth is None:
                continue
            rows.append({"Hole_ID": hid, "Depth_m": depth,
                         "Azimuth": parse_number(f[acol].iloc[i], dc) if acol else None,
                         "Dip": parse_number(f[pcol].iloc[i], dc) if pcol else None,
                         "Source_File_ID": t.source.file_id, "Source_File_Name": t.source.full_path,
                         "Source_Sheet": t.sheet, "Source_Row": int(f["__row__"].iloc[i])})
    if not rows:
        return pd.DataFrame(columns=SURVEY_COLUMNS), issues
    df = pd.DataFrame(rows)
    before = len(df)
    df = df.drop_duplicates(subset=["Hole_ID", "Depth_m", "Azimuth", "Dip"]).sort_values(["Hole_ID", "Depth_m"])
    if len(df) < before:
        issues.append(Issue("INFO", "SURVEY_DUPLICATES_REMOVED", "Identical survey stations removed",
                            count=before - len(df)))
    conflict = df[df.duplicated(subset=["Hole_ID", "Depth_m"], keep=False)]
    for hid in conflict["Hole_ID"].unique():
        issues.append(Issue("WARNING", "SURVEY_CONFLICT", "Different az/dip recorded at the same depth; "
                            "first station kept", hole_id=hid))
    df = df.drop_duplicates(subset=["Hole_ID", "Depth_m"], keep="first")
    bad = df[(df["Depth_m"] < 0) | (df["Azimuth"].notna() & ~df["Azimuth"].between(0, 360))
             | (df["Dip"].notna() & ~df["Dip"].between(-90, 90))]
    for _, r in bad.iterrows():
        issues.append(Issue("ERROR", "SURVEY_INVALID_STATION",
                            f"Station at {r['Depth_m']} m excluded (depth/azimuth/dip out of range)",
                            hole_id=r["Hole_ID"]))
    df = df.drop(index=bad.index)
    return df[SURVEY_COLUMNS].reset_index(drop=True), issues


def normalize_intervals(tables: list[RawTable], parser: SampleIdParser, kind: str) -> pd.DataFrame:
    """Geology / geotech intervals, kept as-is (not mixed with pXRF)."""
    rows = []
    value_cols = {"geology": ["Lithology", "Lith_Code", "Comment"], "geotech": ["RQD", "Recovery", "Comment"]}[kind]
    for t in tables:
        f = t.frame
        hcol, fcol, tcol = t.std_col("Hole_ID"), t.std_col("From_m"), t.std_col("To_m")
        dc = "decimal_comma" in t.notes
        fallback = _file_hole(t, parser)
        for i in range(len(f)):
            hid = canon_hole_id(f[hcol].iloc[i]) if hcol else fallback
            a = parse_number(f[fcol].iloc[i], dc) if fcol else None
            b = parse_number(f[tcol].iloc[i], dc) if tcol else None
            if not hid or a is None or b is None:
                continue
            row = {"Hole_ID": hid, "From_m": a, "To_m": b, "Interval_Valid": bool(b > a >= 0)}
            for vc in value_cols:
                src = t.std_col(vc)
                v = f[src].iloc[i] if src else None
                row[vc] = None if v is None or (isinstance(v, float) and v != v) else (str(v).strip() or None)
            row.update({"Source_File_ID": t.source.file_id, "Source_File_Name": t.source.full_path,
                        "Source_Sheet": t.sheet, "Source_Row": int(f["__row__"].iloc[i])})
            rows.append(row)
    return pd.DataFrame(rows)
