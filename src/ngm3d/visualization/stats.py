"""PXRF_STATISTICS: computed only from valid measurements (normalised ppm).

Below-LOD, missing, unknown-unit, QC and excluded values never enter min/max/mean/...
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .. import config

VALID_STATES = ("VALID", "RELATIVE_ONLY")


def _row(group_type: str, group_value: str, el: str, atype: str, g: pd.DataFrame, pcts) -> dict:
    vals = g.loc[g["Validation_Status"].isin(VALID_STATES), "Normalized_Value_ppm"].dropna().to_numpy(float)
    live = g[~g["Validation_Status"].str.startswith(("QC_", "INCORRECT", "NO_", "HOLE_", "UNKNOWN_DEPTH",
                                                     "NEGATIVE_DEPTH", "DEPTH_GT", "INVALID", "DUPLICATE"))]
    row = {"Group_Type": group_type, "Group": group_value, "Element": el, "Analyte_Type": atype, "Unit": "ppm",
           "Valid_Count": int(len(vals)),
           "LOD_Count": int((live["Validation_Status"] == "BELOW_LOD").sum()),
           "Missing_Count": int(live["Validation_Status"].isin(["MISSING", "NON_NUMERIC"]).sum()),
           "Unit_Unknown_Count": int((live["Validation_Status"] == "UNIT_UNKNOWN").sum())}
    if len(vals):
        row.update({"Min": float(vals.min()), "Max": float(vals.max()), "Mean": float(vals.mean()),
                    "Median": float(np.median(vals)), "Std": float(vals.std(ddof=1)) if len(vals) > 1 else 0.0})
        for p in pcts:
            row[f"P{p}"] = float(np.percentile(vals, p))
    else:
        row.update({k: None for k in ("Min", "Max", "Mean", "Median", "Std")})
        for p in pcts:
            row[f"P{p}"] = None
    return row


def element_statistics(values: pd.DataFrame, readings: pd.DataFrame) -> pd.DataFrame:
    pcts = config.qaqc()["statistics"]["percentiles"]
    if values.empty:
        return pd.DataFrame()
    v = values.merge(readings[["Reading_UID", "Instrument_Profile", "Measurement_Method"]], on="Reading_UID",
                     how="left")
    v["Validation_Status"] = v["Validation_Status"].astype(str)
    rows = []
    for (el, at), g in v.groupby(["Element", "Analyte_Type"]):
        rows.append(_row("ALL", "ALL", el, at, g, pcts))
        for inst, gi in g.groupby("Instrument_Profile"):
            rows.append(_row("INSTRUMENT", str(inst), el, at, gi, pcts))
        for meth, gm in g.groupby("Measurement_Method"):
            rows.append(_row("METHOD", str(meth), el, at, gm, pcts))
    out = pd.DataFrame(rows)
    order = out[out["Group_Type"] == "ALL"].sort_values("Valid_Count", ascending=False)["Element"].tolist()
    out["_o"] = out["Element"].map({e: i for i, e in enumerate(order)})
    return out.sort_values(["_o", "Group_Type", "Group"]).drop(columns="_o").reset_index(drop=True)
