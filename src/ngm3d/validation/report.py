"""Validation report (Markdown, in memory). Same structure for every dataset."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pandas as pd


def _md_table(df: pd.DataFrame, max_rows: int = 200) -> str:
    if df is None or df.empty:
        return "_none_\n"
    df = df.head(max_rows)
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            if isinstance(v, float):
                v = "" if pd.isna(v) else f"{v:,.3f}".rstrip("0").rstrip(".")
            cells.append(str(v).replace("|", "/").replace("\n", " "))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render_report(meta: dict[str, Any], built: dict[str, Any], summary: dict[str, Any], disc) -> str:
    out: list[str] = []
    w = out.append
    w(f"# Validation report / Баталгаажуулалтын тайлан — {meta.get('project_name')}\n")
    if meta.get("synthetic"):
        w("> **SYNTHETIC DEMO DATA** — generated test fixture, not exploration data.\n")
    w(f"- Source / Эх сурвалж: {meta.get('source_type')} `{meta.get('source_name')}` ({meta.get('source_url')})  ")
    if meta.get("hole_filter"):
        w(f"- Hole filter: `{meta.get('hole_filter')}`  ")
    w(f"- Processed (live, not stored): {meta.get('processed_at', '')}  ")
    w(f"- Engine: {meta.get('engine_version')} · template {meta.get('visualization_template')}  ")
    w(f"- Status: **{meta.get('status')}**\n")
    w("> pXRF results are field screening measurements. They are **not laboratory assay results** and "
      "**not verified mineral resources**.\n")

    w("## 1. Summary / Хураангуй\n")
    keys = ["source_files", "holes_collar", "holes_with_pxrf", "holes_in_3d", "readings_total", "readings_valid",
            "readings_relative_only", "readings_qc", "readings_excluded", "export_duplicates_removed",
            "repeat_readings", "pxrf_values", "values_valid", "values_below_lod", "values_unit_unknown",
            "survey_holes"]
    w(_md_table(pd.DataFrame([{"Metric": k, "Value": summary.get(k)} for k in keys])))
    w(f"Areas: {', '.join(summary.get('areas', [])) or '—'}  \n")
    w(f"Elements/oxides detected ({len(summary.get('elements', []))}): {', '.join(summary.get('elements', []))}\n")

    w("## 2. Source discovery / Файл илрүүлэлт\n")
    st = Counter(r["status"].split(":")[0].split(" (")[0] for r in disc.file_reports)
    w(_md_table(pd.DataFrame([{"Status": k, "Files": v} for k, v in st.most_common()])))
    w(f"Tables by kind: {summary.get('tables_by_kind')}\n")
    parsed = [{"File": r["path"], "Sheet": t["sheet"] or "", "Kind": t["kind"], "Rows": t["rows"],
               "Header row": t["header_row"], "Instrument": t["instrument_profile"] or ""}
              for r in disc.file_reports for t in r["tables"]]
    w(_md_table(pd.DataFrame(parsed), 400))

    w("## 3. Coordinates & trajectories / Координат ба траектор\n")
    crs = built["crs"]
    w(f"- CRS: **{crs.get('status')}** {crs.get('text') or ''} {('EPSG:' + str(crs['epsg'])) if crs.get('epsg') else '(no EPSG assigned)'}  ")
    dc = built["dip_convention"]
    w(f"- Dip convention: {dc['convention']} ({dc['status']})  ")
    xy = built["collar"]["XY_Check"].value_counts().to_dict() if len(built["collar"]) else {}
    w(f"- X/Y order check: {xy}  ")
    comp = built["completeness"]
    if len(comp):
        w(f"- Trajectory methods: {comp['Trajectory_Method'].value_counts().to_dict()}  ")
        w(f"- Coordinate modes: {comp['Coordinate_Mode'].value_counts().to_dict()}\n")
        w("STRAIGHT_ASSUMED = no downhole survey; a straight hole from collar azimuth/dip is assumed "
          "(not a surveyed trajectory).\n")

    w("## 4. QA/QC\n")
    r = built["readings"]
    if len(r):
        ex = r[r["Exclusion_Reason"] != ""]["Exclusion_Reason"].value_counts().reset_index()
        ex.columns = ["Reason", "Readings"]
        w("### Readings separated from the main model\n")
        w(_md_table(ex))
        rep = r[r["Repeat_Flag"] != ""]["Repeat_Flag"].value_counts().to_dict()
        w(f"True repeats kept (not averaged): {rep or 'none'}  \n")
    w(f"Export duplicates removed (kept once): {len(built['duplicates'])}\n")
    hints = built.get("unit_hints") or []
    if hints:
        w("### Unknown units — need confirmation / Нэгж баталгаажуулах шаардлагатай\n")
        w("Values with unknown units are kept as original and are NOT converted or merged with ppm data. "
          "The ratio below is a hint only.\n")
        w(_md_table(pd.DataFrame(hints)))

    w("## 5. Completeness by hole / Цооногийн бүрдэл\n")
    if len(comp):
        cols = ["Hole_ID", "Area", "Has_Collar", "Has_Elevation", "Has_Azimuth", "Has_Dip", "Has_Total_Depth",
                "Survey_Stations", "pXRF_Readings", "Valid_Readings", "Excluded_Readings", "Trajectory_Method",
                "Coordinate_Mode", "In_3D_Model", "Issues"]
        w(_md_table(comp[cols], 1000))

    w("## 6. Issues / Анхааруулга\n")
    issues = built["issues"]
    if issues:
        df = pd.DataFrame([i.as_dict() for i in issues])
        agg = df.groupby(["severity", "code"]).size().reset_index(name="count").sort_values(
            ["severity", "count"], ascending=[True, False])
        w(_md_table(agg))
        w("<details><summary>All issues</summary>\n\n")
        cols = [c for c in ["severity", "code", "hole_id", "source", "count", "message"] if c in df.columns]
        w(_md_table(df[cols], 2000))
        w("\n</details>\n")
    else:
        w("_none_\n")

    w("## 7. Notes / Тэмдэглэл\n")
    w("- pXRF anomaly thresholds in the viewer are statistical (percentiles of valid readings), "
      "**not economic cut-off grades**.\n- No resource estimation or block model is produced.\n"
      "- Unknown/below-LOD values are never replaced with 0; incompatible units are never mixed.\n"
      "- This report and the model exist only in the dashboard session; nothing is stored.\n")
    return "\n".join(out)
