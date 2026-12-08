"""PXRF_STATISTICS: computed only from valid measurements (normalised ppm).

Below-LOD, missing, unknown-unit, QC and excluded values never enter min/max/mean/...
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .. import config

VALID_STATES = ("VALID", "RELATIVE_ONLY")


_NOT_LIVE = ("QC_", "INCORRECT", "NO_", "HOLE_", "UNKNOWN_DEPTH", "NEGATIVE_DEPTH", "DEPTH_GT", "INVALID",
             "DUPLICATE")


def _row(group_type: str, group_value: str, el: str, atype: str, ppm: np.ndarray, st: np.ndarray,
         flags: dict[str, np.ndarray], pcts) -> dict:
    """One statistics row from the values of one group: `st` are status codes, `flags` maps a
    status-code property (valid / live / lod / missing / unit_unknown) to a lookup array."""
    vals = ppm[flags["valid"][st] & ~np.isnan(ppm)]
    live = flags["live"][st]
    row = {"Group_Type": group_type, "Group": group_value, "Element": el, "Analyte_Type": atype, "Unit": "ppm",
           "Valid_Count": int(len(vals)),
           "LOD_Count": int((live & flags["lod"][st]).sum()),
           "Missing_Count": int((live & flags["missing"][st]).sum()),
           "Unit_Unknown_Count": int((live & flags["unit_unknown"][st]).sum())}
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


def _codes(series: pd.Series) -> tuple[np.ndarray, list]:
    """Integer codes (-1 = missing) and labels of a column (categorical or not)."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        return series.cat.codes.to_numpy(), list(series.cat.categories)
    codes, uniques = pd.factorize(series, sort=True)
    return codes, list(uniques)


def _groups(codes: np.ndarray, labels: list, idx: np.ndarray):
    """(label, row indices) of each group present among `idx`, in label order (missing dropped)."""
    sub = codes[idx]
    order = np.argsort(sub, kind="stable")
    sub_sorted = sub[order]
    bounds = np.flatnonzero(np.diff(sub_sorted)) + 1
    for part in np.split(order, bounds):
        if len(part) and sub[part[0]] >= 0:
            yield labels[sub[part[0]]], idx[part]


def element_statistics(values: pd.DataFrame, readings: pd.DataFrame) -> pd.DataFrame:
    """v4.8: computed on integer codes and one float array (the v4.7 per-group DataFrame copies of the
    whole value table peaked at ~180 MB for 15,000 readings x 56 elements). Same rows and numbers."""
    pcts = config.qaqc()["statistics"]["percentiles"]
    if values.empty:
        return pd.DataFrame()
    uids = pd.Index(readings["Reading_UID"])
    if uids.is_unique:
        pos = uids.get_indexer(values["Reading_UID"])
    else:  # not expected (a reading's UID is unique): first reading of a UID
        first = ~uids.duplicated()
        pos = pd.Index(readings["Reading_UID"][first]).get_indexer(values["Reading_UID"])
        readings = readings[first]
    inst_c, inst_l = _codes(readings["Instrument_Profile"])
    meth_c, meth_l = _codes(readings["Measurement_Method"])
    has = pos >= 0
    inst = np.where(has, inst_c[np.where(has, pos, 0)] if len(inst_c) else -1, -1)
    meth = np.where(has, meth_c[np.where(has, pos, 0)] if len(meth_c) else -1, -1)
    el_c, el_l = _codes(values["Element"])
    at_c, at_l = _codes(values["Analyte_Type"])
    st_c, st_l = _codes(values["Validation_Status"].astype(str) if not isinstance(
        values["Validation_Status"].dtype, pd.CategoricalDtype) else values["Validation_Status"])
    st_l = [str(x) for x in st_l]
    st = np.where(st_c >= 0, st_c, len(st_l))  # a missing status: "nan", as v4.7's astype(str)
    st_l = st_l + ["nan"]
    flags = {"valid": np.array([x in VALID_STATES for x in st_l]),
             "live": np.array([not x.startswith(_NOT_LIVE) for x in st_l]),
             "lod": np.array([x == "BELOW_LOD" for x in st_l]),
             "missing": np.array([x in ("MISSING", "NON_NUMERIC") for x in st_l]),
             "unit_unknown": np.array([x == "UNIT_UNKNOWN" for x in st_l])}
    ppm = pd.to_numeric(values["Normalized_Value_ppm"], errors="coerce").to_numpy(dtype=float)
    pair = np.where((el_c >= 0) & (at_c >= 0), el_c.astype(np.int64) * (len(at_l) + 1) + at_c, -1)
    pair_l = {int(e) * (len(at_l) + 1) + int(a): (el_l[e], at_l[a]) for e in range(len(el_l)) for a in range(len(at_l))}
    keys = sorted({int(k) for k in np.unique(pair) if k >= 0}, key=lambda k: (str(pair_l[k][0]), str(pair_l[k][1])))
    order = np.argsort(pair, kind="stable")
    ps = pair[order]
    rows = []
    for k in keys:
        lo, hi = np.searchsorted(ps, k, "left"), np.searchsorted(ps, k, "right")
        idx = np.sort(order[lo:hi])
        el, at = pair_l[k]
        rows.append(_row("ALL", "ALL", el, at, ppm[idx], st[idx], flags, pcts))
        for name, gi in _groups(inst, inst_l, idx):
            rows.append(_row("INSTRUMENT", str(name), el, at, ppm[gi], st[gi], flags, pcts))
        for name, gm in _groups(meth, meth_l, idx):
            rows.append(_row("METHOD", str(name), el, at, ppm[gm], st[gm], flags, pcts))
    out = pd.DataFrame(rows)
    order_el = out[out["Group_Type"] == "ALL"].sort_values("Valid_Count", ascending=False)["Element"].tolist()
    out["_o"] = out["Element"].map({e: i for i, e in enumerate(order_el)})
    return out.sort_values(["_o", "Group_Type", "Group"]).drop(columns="_o").reset_index(drop=True)
