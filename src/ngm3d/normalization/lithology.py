"""v5.3 lithology from geological logs: one log per drillhole, validated, with colours.

A geological log workbook often holds several From/To tables besides the interval log itself: lithological
units (merged intervals), drilling runs with the rock at mid-run, core boxes, structures. And a hole may have
several revisions of its log. This module picks, for every drillhole:

1. per workbook, the interval-log table (sheet name and columns; the others are listed, never mixed in);
2. per hole, one workbook: the highest revision written in the file name ("Rev2", "_v3", "R1"), then the most
   recently modified, then the one with the most intervals. The other files are listed as superseded.

Intervals are never interpolated, merged or invented: gaps stay gaps, overlaps and invalid intervals are
reported (invalid ones are not drawn), and every choice is stated in the lithology report.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from ..models import Issue

LITH_COLUMNS = ["Hole_ID", "From_m", "To_m", "Lith_Key", "Lith_Code", "Lithology", "Description",
                "Source_File_ID", "Source_File_Name", "Source_Sheet", "Source_Row"]

_GOOD_SHEET = re.compile(r"interval|\blog\b|logging|lith|литолог|бүртгэл|чулуулаг", re.I)
_SIDE_SHEET = re.compile(r"\brun|unit|box|struct|summar|rock total|\brocks?\b|sampl|geotech|rqd|recover|photo|"
                         r"code|guide|legend|хураангуй", re.I)
_REV = re.compile(r"(?:(?<![a-z])rev(?:ision)?\.?|[_\-\s]v|[_\-\s]r)[\s_\-]?(\d{1,3})(?![\d])", re.I)


def revision(name: str) -> int:
    """Revision number written in a file name (0 when none): 'X_Rev2.xlsx' -> 2, 'X_v3.xlsx' -> 3."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", re.split(r"[/\\\\]", name or "")[-1])
    found = [int(m.group(1)) for m in _REV.finditer(stem)]
    return max(found) if found else 0


def _sheet_rank(sheet: str | None, has_code: bool, has_desc: bool, n: int) -> tuple:
    s = sheet or ""
    return (bool(_GOOD_SHEET.search(s)) and not _SIDE_SHEET.search(s), not _SIDE_SHEET.search(s), has_code,
            has_desc, n)


def lith_key(code: Any, name: Any) -> str:
    """The legend key of an interval: its code (upper case) when logged, else its rock name."""
    c = str(code).strip() if code is not None and str(code).strip() else ""
    if c:
        return c.upper()
    n = str(name).strip() if name is not None else ""
    return n.upper() if n else ""


def select_lithology(geology: pd.DataFrame, modified: dict[str, str | None],
                     total_depth: dict[str, float] | None = None
                     ) -> tuple[pd.DataFrame, list[dict[str, Any]], list[Issue]]:
    """(chosen intervals, per-hole report, issues) from the normalised geology rows of every log table."""
    issues: list[Issue] = []
    report: list[dict[str, Any]] = []
    if geology is None or not len(geology):
        return pd.DataFrame(columns=LITH_COLUMNS), report, issues
    g = geology.copy()
    for c in ("Lithology", "Lith_Code", "Comment"):
        if c not in g.columns:
            g[c] = None
    g = g[g["Lithology"].notna() | g["Lith_Code"].notna()]
    total_depth = total_depth or {}
    chosen: list[pd.DataFrame] = []
    for hole, gh in g.groupby("Hole_ID", sort=True):
        # 1) per workbook: the interval-log table
        per_file: list[dict[str, Any]] = []
        for fid, gf in gh.groupby("Source_File_ID", sort=False):
            tables = []
            for sheet, gs in gf.groupby(gf["Source_Sheet"].fillna(""), sort=False):
                rank = _sheet_rank(sheet, gs["Lith_Code"].notna().any(), gs["Comment"].notna().any(), len(gs))
                tables.append((rank, sheet, gs))
            tables.sort(key=lambda x: x[0], reverse=True)
            name = str(gf["Source_File_Name"].iloc[0])
            per_file.append({"file_id": fid, "name": name, "sheet": tables[0][1], "rows": tables[0][2],
                             "other_sheets": [t[1] for t in tables[1:]], "rev": revision(name.rsplit("/", 1)[-1]),
                             "modified": modified.get(fid) or ""})
        # 2) per hole: one workbook
        per_file.sort(key=lambda f: (f["rev"], f["modified"], len(f["rows"])), reverse=True)
        best = per_file[0]
        rows = best["rows"].sort_values(["From_m", "To_m"]).reset_index(drop=True)
        valid = rows["Interval_Valid"].astype(bool) if "Interval_Valid" in rows.columns else \
            (rows["To_m"] > rows["From_m"]) & (rows["From_m"] >= 0)
        bad = rows[~valid]
        rows = rows[valid].reset_index(drop=True)
        gaps, gap_m, overlaps = 0, 0.0, 0
        prev_to = None
        for a, b in zip(rows["From_m"], rows["To_m"]):
            if prev_to is not None:
                if a > prev_to + 0.005:
                    gaps += 1
                    gap_m += a - prev_to
                elif a < prev_to - 0.005:
                    overlaps += 1
            prev_to = b if prev_to is None else max(prev_to, b)
        eoh = total_depth.get(hole)
        beyond = float(rows["To_m"].max() - eoh) if eoh and len(rows) and rows["To_m"].max() > eoh + 0.05 else 0.0
        out = pd.DataFrame({
            "Hole_ID": hole, "From_m": rows["From_m"].astype(float), "To_m": rows["To_m"].astype(float),
            "Lith_Key": [lith_key(c, n) for c, n in zip(rows["Lith_Code"], rows["Lithology"])],
            "Lith_Code": rows["Lith_Code"], "Lithology": rows["Lithology"], "Description": rows["Comment"],
            "Source_File_ID": rows["Source_File_ID"], "Source_File_Name": rows["Source_File_Name"],
            "Source_Sheet": rows["Source_Sheet"], "Source_Row": rows["Source_Row"]})
        chosen.append(out)
        first = float(rows["From_m"].min()) if len(rows) else None
        last = float(rows["To_m"].max()) if len(rows) else None
        rep = {"hole": hole, "file": best["name"], "sheet": best["sheet"], "intervals": int(len(rows)),
               "from_m": first, "to_m": last, "logged_m": round(float((rows["To_m"] - rows["From_m"]).sum()), 2),
               "gaps": gaps, "gap_m": round(gap_m, 2), "overlaps": overlaps, "invalid": int(len(bad)),
               "beyond_eoh_m": round(beyond, 2) if beyond else 0.0, "eoh_m": eoh,
               "superseded": [f["name"] for f in per_file[1:]], "other_sheets": best["other_sheets"],
               "choice": ("revision" if len(per_file) > 1 and best["rev"] > per_file[1]["rev"] else
                          "latest" if len(per_file) > 1 and best["modified"] > per_file[1]["modified"] else
                          "most_intervals" if len(per_file) > 1 else "only")}
        report.append(rep)
        if len(bad):
            issues.append(Issue("WARNING", "LITHOLOGY_INVALID_INTERVAL", f"{len(bad)} log interval(s) with To <= From "
                                "or a negative depth are not drawn", hole_id=hole, count=int(len(bad))))
        if overlaps:
            issues.append(Issue("WARNING", "LITHOLOGY_OVERLAP", f"{overlaps} overlapping log interval(s) - check the "
                                "log; both are drawn", hole_id=hole, count=overlaps))
        if beyond:
            issues.append(Issue("WARNING", "LITHOLOGY_BEYOND_EOH", f"the log reaches {beyond:.2f} m beyond the "
                                "collar's total depth; the part beyond the trace end is not drawn", hole_id=hole))
    df = pd.concat(chosen, ignore_index=True) if chosen else pd.DataFrame(columns=LITH_COLUMNS)
    return df[LITH_COLUMNS], report, issues


def lithology_colors(keys_by_length: list[tuple[str, str]], cfg: dict[str, Any]) -> dict[str, str]:
    """Colour per legend key from the configured rules (rock name first, then code); unmatched keys take
    the fallback colours in a fixed order (keys sorted by logged thickness, longest first)."""
    rules = [(re.compile(r["match"], re.I), r["color"]) for r in (cfg.get("rules") or []) if r.get("match")]
    fallback = list(cfg.get("fallback") or ["#4C9AC9"])
    out: dict[str, str] = {}
    k = 0
    for key, name in keys_by_length:
        color = None
        for text in (name or "", key or ""):
            for rx, c in rules:
                if text and rx.search(text.strip()):
                    color = c
                    break
            if color:
                break
        if not color:
            color = fallback[k % len(fallback)]
            k += 1
        out[key] = color
    return out


def lithology_block(lith: pd.DataFrame, report: list[dict[str, Any]], hidx: dict[str, int],
                    cfg: dict[str, Any]) -> dict[str, Any]:
    """The payload's lithology: legend entries (key, names, colour, thickness, holes) and the intervals of the
    holes in the model as compact arrays (hole index, from, to, legend index, description)."""
    if lith is None or not len(lith):
        return {"codes": [], "intervals": {"hole": [], "from": [], "to": [], "code": [], "desc": []},
                "report": report}
    lith = lith[lith["Hole_ID"].isin(hidx)]
    thick = (lith["To_m"] - lith["From_m"]).groupby(lith["Lith_Key"]).sum().sort_values(ascending=False)
    names: dict[str, list[str]] = {}
    for key, name in zip(lith["Lith_Key"], lith["Lithology"]):
        if isinstance(name, str) and name.strip() and name.strip() not in names.setdefault(key, []):
            names[key].append(name.strip())
        names.setdefault(key, [])
    keys = list(thick.index)
    colors = lithology_colors([(k, (names.get(k) or [""])[0]) for k in keys], cfg)
    kidx = {k: i for i, k in enumerate(keys)}
    holes_per = lith.groupby("Lith_Key")["Hole_ID"].nunique().to_dict()
    codes = [{"key": k, "names": names.get(k, [])[:4], "color": colors[k], "thickness_m": round(float(thick[k]), 2),
              "holes": int(holes_per.get(k, 0))} for k in keys]
    cap = int(cfg.get("max_description_chars", 400))

    def desc(v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            return ""
        v = " ".join(v.split())
        return v if len(v) <= cap else v[:cap - 1].rstrip() + "…"

    return {"codes": codes,
            "intervals": {"hole": [hidx[h] for h in lith["Hole_ID"]],
                          "from": [round(float(x), 3) for x in lith["From_m"]],
                          "to": [round(float(x), 3) for x in lith["To_m"]],
                          "code": [kidx[k] for k in lith["Lith_Key"]],
                          "desc": [desc(v) for v in lith["Description"]]},
            "report": report}


def lithology_status(report: list[dict[str, Any]], holes_in_model: set[str]) -> dict[str, Any]:
    """summary.statuses.lithology: LITHOLOGY_READY (every modelled hole with a log has it drawn and no log
    issue), LITHOLOGY_PARTIAL (log issues, or logs only for some holes), NOT_FOUND (no log table read)."""
    if not report:
        return {"status": "NOT_FOUND", "holes": 0, "intervals": 0,
                "reason": "no geological log table (From / To + lithology) was found in the source tables"}
    drawn = [r for r in report if r["hole"] in holes_in_model]
    probs = sum(1 for r in drawn if r["invalid"] or r["overlaps"] or r["beyond_eoh_m"])
    no_hole = [r["hole"] for r in report if r["hole"] not in holes_in_model]
    missing = len(holes_in_model) - len(drawn)
    st = "LITHOLOGY_READY" if drawn and not probs else "LITHOLOGY_PARTIAL" if drawn else "NOT_DRAWN"
    why = []
    if probs:
        why.append(f"{probs} log(s) with invalid / overlapping intervals or depths beyond EOH")
    if missing > 0:
        why.append(f"{missing} drillhole(s) in the model have no geological log")
    if no_hole:
        why.append(f"{len(no_hole)} log(s) name a drillhole that is not in the 3D model")
    return {"status": st, "holes": len(drawn), "intervals": int(sum(r["intervals"] for r in drawn)),
            "holes_without_log": max(0, missing), "logs_without_hole": len(no_hole), "reason": "; ".join(why)}


__all__ = ["LITH_COLUMNS", "revision", "lith_key", "select_lithology", "lithology_colors", "lithology_block",
           "lithology_status"]
