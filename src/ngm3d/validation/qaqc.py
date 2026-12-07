"""QA/QC engine. Same rules for every dataset (config/qaqc_rules.yaml).

Reading Validation_Status:
    VALID          in the absolute 3D model
    RELATIVE_ONLY  located relative to collar only (collar elevation missing)
    QC             QA/QC sample (CRM, blank, calibration, field duplicate) - separate table
    EXCLUDED       see Exclusion_Reason
Export duplicates are removed from the normalised set and logged in PXRF_DUPLICATES.
True repeats (same hole + depth, different reading) are all kept with Repeat_Flag.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .. import config
from ..discovery.schema import normalize_header
from ..models import Issue
from ..parsers.values import parse_number, sig_round


@dataclass
class QAQCResult:
    readings: pd.DataFrame
    values: pd.DataFrame
    duplicates: pd.DataFrame
    issues: list[Issue] = field(default_factory=list)


# ------------------------------------------------------------------ QC samples
def _qc_patterns():
    rules = config.qaqc()
    pats = {k: [re.compile(p, re.IGNORECASE) for p in v] for k, v in rules["qc_sample_patterns"].items()}
    types = {k: {normalize_header(x) for x in v} for k, v in rules["qc_sample_type_values"].items()}
    return pats, types


def _s(v) -> str | None:
    """Text or None (treats None/NaN/'' as missing, whatever the column dtype)."""
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


def flag_qc_samples(readings: pd.DataFrame) -> pd.Series:
    pats, types = _qc_patterns()
    dup_suffix = re.compile(r"(?:^|[\s_\-])(dup|duplicate|fd)(?:$|[\s_\-\d])", re.IGNORECASE)
    out = []
    has_hole = readings["Sample_Has_Hole"] if "Sample_Has_Hole" in readings else pd.Series(
        readings["Hole_Status"] == "MATCHED", index=readings.index)
    for st, sid, in_sample in zip(readings["Sample_Type_Raw"], readings["Sample_ID"], has_hole):
        st, sid = _s(st), _s(sid)
        flag = ""
        if st:
            nst = normalize_header(st)
            for k, vals in types.items():
                if nst in vals:
                    flag = k
                    break
        if not flag and sid:
            # Sample-ID patterns apply only if the sample ID does not itself contain a collar hole ID.
            if not bool(in_sample):
                for k, plist in pats.items():
                    if any(p.search(sid) for p in plist):
                        flag = k
                        break
            elif dup_suffix.search(sid):
                flag = "QC_DUPLICATE"
        out.append(flag)
    return pd.Series(out, index=readings.index, dtype=object)


# ------------------------------------------------------------------ duplicates
def _signatures(values: pd.DataFrame) -> dict[str, dict[str, float]]:
    num = values[values["Value_Flag"] == "OK"]
    sig: dict[str, dict[str, float]] = {}
    raw = num["Original_Value"].map(parse_number)
    for uid, el, v, unit in zip(num["Reading_UID"], num["Element"], raw, num["Original_Unit"]):
        if v is None:
            continue
        sig.setdefault(uid, {})[f"{el}|{unit}"] = sig_round(float(v), 4)
    return sig


def _compatible(a: pd.Series, b: pd.Series) -> bool:
    for col, n in (("Measurement_ID", None), ("Measurement_Time", 16), ("Instrument_Serial", None)):
        va, vb = _s(a[col]), _s(b[col])
        if va and vb and va[:n] != vb[:n]:
            return False
    return True


def find_export_duplicates(readings: pd.DataFrame, values: pd.DataFrame) -> pd.Series:
    """Return Reading_UID -> primary Reading_UID for readings that are export duplicates."""
    sig = _signatures(values)
    r = readings.copy()
    r["_n"] = r["Reading_UID"].map(lambda u: len(sig.get(u, {})))
    r["_key"] = list(zip(r["Hole_ID"].fillna(r["Hole_Candidate"]).fillna(""),
                         r["Sample_ID"].fillna("").str.strip().str.lower(),
                         r["Depth_m"].round(2).fillna(-1e9)))
    dup_of: dict[str, str] = {}
    for _, g in r.groupby("_key", sort=False):
        if len(g) < 2:
            continue
        g = g.sort_values(["_n", "Source_File_Name", "Source_Row"], ascending=[False, True, True])
        kept: list[pd.Series] = []
        for _, row in g.iterrows():
            s_row = sig.get(row["Reading_UID"], {})
            match = None
            for k in kept:
                if not _compatible(k, row):
                    continue
                s_k = sig.get(k["Reading_UID"], {})
                common = set(s_k) & set(s_row)
                if not s_row and not s_k:
                    continue
                if len(common) >= min(3, len(s_row)) and len(common) > 0 and all(
                        s_k[c] == s_row[c] for c in common):
                    match = k
                    break
            if match is not None:
                dup_of[row["Reading_UID"]] = match["Reading_UID"]
            else:
                kept.append(row)
    return pd.Series(dup_of, dtype=object)


# ------------------------------------------------------------------ main
def apply_qaqc(readings: pd.DataFrame, values: pd.DataFrame, collars: pd.DataFrame,
               trajectories: dict) -> QAQCResult:
    rules = config.qaqc()
    tol = float(rules["depth"].get("eoh_tolerance_m", 0.05))
    issues: list[Issue] = []
    r = readings.copy()
    r["QC_Flag"] = flag_qc_samples(r)

    dup = find_export_duplicates(r, values)
    duplicates = r[r["Reading_UID"].isin(dup.index)].copy()
    duplicates["Duplicate_Of"] = duplicates["Reading_UID"].map(dup)
    if len(duplicates):
        issues.append(Issue("INFO", "EXPORT_DUPLICATES_REMOVED",
                            "Identical readings found in more than one export (e.g. .xlsx/.csv/Google Sheet "
                            "copies or integrated files); kept once.", count=len(duplicates)))
    r = r[~r["Reading_UID"].isin(dup.index)].reset_index(drop=True)
    v = values[~values["Reading_UID"].isin(dup.index)].reset_index(drop=True)

    collar_idx = collars.set_index("Hole_ID") if len(collars) else pd.DataFrame()
    reasons = []
    statuses = []
    for _, row in r.iterrows():
        reason, status = "", "VALID"
        hid = _s(row["Hole_ID"])
        tr = trajectories.get(hid) if hid else None
        if row["QC_Flag"]:
            reason, status = f"QC_{row['QC_Flag']}", "QC"
        elif row["Hole_Status"] == "HOLE_AMBIGUOUS":
            reason = "HOLE_AMBIGUOUS"
        elif row["Hole_Status"] == "UNKNOWN_HOLE":
            reason = "INCORRECT_HOLE_ID"
        elif row["Hole_Status"] == "NO_HOLE" or not hid:
            reason = "NO_HOLE_ID"
        elif hid not in collar_idx.index:
            reason = "NO_COLLAR"
        elif pd.isna(row["Depth_m"]):
            reason = "UNKNOWN_DEPTH"
        elif row["Depth_m"] < 0:
            reason = "NEGATIVE_DEPTH"
        elif pd.notna(collar_idx.loc[hid, "Total_Depth"]) and row["Depth_m"] > collar_idx.loc[hid, "Total_Depth"] + tol:
            reason = "DEPTH_GT_EOH"
        elif tr is None or tr.coord_mode == "NONE":
            reason = "INVALID_COORDINATES"
        elif tr.method == "NO_TRAJECTORY":
            reason = "NO_TRAJECTORY"
        elif tr.coord_mode == "RELATIVE":
            status = "RELATIVE_ONLY"
        if reason and status == "VALID":
            status = "EXCLUDED"
        reasons.append(reason)
        statuses.append(status)
    r["Exclusion_Reason"] = reasons
    r["Validation_Status"] = statuses

    # File-name depth range is only a plausibility check (warning, no exclusion).
    out_rng = r[(r["Depth_m"].notna()) & r["File_Depth_Min"].notna() &
                ((r["Depth_m"] < r["File_Depth_Min"] - 1) | (r["Depth_m"] > r["File_Depth_Max"] + 1))]
    for fn, g in out_rng.groupby("Source_File_Name"):
        issues.append(Issue("WARNING", "DEPTH_OUTSIDE_FILE_NAME_RANGE",
                            "Reading depths fall outside the depth range written in the file name; check "
                            "sample IDs / depth column", source=str(fn), count=len(g)))

    # True repeats: same hole and depth, different readings. All kept, never averaged.
    r["Repeat_Flag"] = ""
    r["Repeat_Group"] = ""
    live = r[r["Validation_Status"].isin(["VALID", "RELATIVE_ONLY"])]
    if len(live):
        keys = live["Hole_ID"].astype(str) + "@" + live["Depth_m"].round(2).map(lambda x: f"{x:.2f}")
        counts = keys.map(keys.value_counts())
        multi_instr = live.groupby(keys)["Instrument_Profile"].transform("nunique")
        r.loc[live.index, "Repeat_Group"] = np.where(counts > 1, keys, "")
        r.loc[live.index, "Repeat_Flag"] = np.where(
            counts > 1, np.where(multi_instr > 1, "REPEAT_MULTI_INSTRUMENT", "REPEAT"), "")

    # Value-level status
    rs = r.set_index("Reading_UID")
    v = v.merge(rs[["Validation_Status", "Exclusion_Reason"]].rename(
        columns={"Validation_Status": "_rs", "Exclusion_Reason": "_rr"}), left_on="Reading_UID",
        right_index=True, how="left")
    vs = np.where(v["_rs"].isin(["EXCLUDED", "QC"]), v["_rr"],
                  np.where(v["Value_Flag"] != "OK", v["Value_Flag"],
                           np.where(v["Original_Unit"] == "UNKNOWN", "UNIT_UNKNOWN",
                                    np.where(v["_rs"] == "RELATIVE_ONLY", "RELATIVE_ONLY", "VALID"))))
    v["Validation_Status"] = vs
    v = v.drop(columns=["_rs", "_rr"])

    for reason, g in r[r["Exclusion_Reason"] != ""].groupby("Exclusion_Reason"):
        sev = "INFO" if reason.startswith("QC_") else "WARNING"
        issues.append(Issue(sev, reason, f"{len(g)} readings separated from the main 3D model", count=len(g)))
    return QAQCResult(r, v, duplicates.reset_index(drop=True), issues)
