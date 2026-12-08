"""pXRF normalisation: wide instrument exports -> readings table + long analyte table.

readings: one row per instrument reading (provenance, hole, depth, instrument, method).
values:   one row per reading x analyte (original value/unit, normalised ppm, LOD flag).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re

import numpy as np
import pandas as pd

from ..models import Issue, RawTable
from ..parsers.pxrf_adapters import PXRFAdapter, select_adapter
from ..parsers.sample_id import SampleIdParser, canon_hole_id, depth_range_from_name
from ..parsers.values import BELOW_LOD, OK, ValueParser, parse_number, unit_factor
from ..parsers.values import MISSING as MISSING_FLAG
from .overrides import Overrides

READING_COLUMNS = [
    "Reading_UID", "Hole_ID", "Hole_Status", "Hole_ID_Source", "Hole_Candidate", "Sample_ID", "Measurement_ID",
    "Depth_m", "Depth_From", "Depth_To", "Depth_Source", "Measurement_Time", "Instrument", "Instrument_Profile",
    "Instrument_Serial", "Measurement_Method", "Beam_Status", "Sample_Type_Raw", "Sample_Has_Hole", "Source_File_ID",
    "Source_File_Name", "Source_Sheet", "Source_Row", "File_Depth_Min", "File_Depth_Max", "Data_Kind",
]
VALUE_COLUMNS = [
    "Reading_UID", "Element", "Analyte_Type", "Original_Value", "Original_Unit", "Unit_Source",
    "Normalized_Value_ppm", "Measurement_Error", "Error_Sigma", "Detection_Limit", "Value_Flag", "LOD_Flag",
]
_PURE_DEPTH = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(?:m|м)?\s*(?:[-–]\s*(\d+(?:[.,]\d+)?)\s*(?:m|м)?)?\s*$")


def _text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float):
        if v != v:
            return None
        if v.is_integer():
            return str(int(v))
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    s = str(v).strip()
    return s or None


def _timestamp(date_v, time_v) -> str | None:
    def as_dt(v):
        if isinstance(v, dt.datetime):
            return v
        if isinstance(v, dt.date):
            return dt.datetime(v.year, v.month, v.day)
        if v is None or str(v).strip() == "":
            return None
        try:
            ts = pd.to_datetime(str(v), errors="coerce", dayfirst=False)
            return None if pd.isna(ts) else ts.to_pydatetime()
        except (ValueError, TypeError, OverflowError):
            return None

    d = as_dt(date_v)
    if d is None:
        return _text(date_v)
    if time_v is not None and str(time_v).strip():
        if isinstance(time_v, dt.time):
            d = d.replace(hour=time_v.hour, minute=time_v.minute, second=time_v.second)
        elif isinstance(time_v, dt.datetime):
            d = d.replace(hour=time_v.hour, minute=time_v.minute, second=time_v.second)
        else:
            t = pd.to_datetime(str(time_v), errors="coerce")
            if not pd.isna(t):
                d = d.replace(hour=t.hour, minute=t.minute, second=t.second)
    return d.strftime("%Y-%m-%dT%H:%M:%S")


def _uid(*parts) -> str:
    return hashlib.sha1("|".join("" if p is None else str(p) for p in parts).encode()).hexdigest()[:16]


def _resolve_hole(row_hole, sample, file_holes: list[str], file_candidate: str | None,
                  parser: SampleIdParser, use_sample_depth: bool):
    """Return (hole, status, source, candidate, depth_from, depth_to, depth_source)."""
    d_from = d_to = None
    d_src = None
    if sample:
        res = parser.parse(sample)
        if res.depth_from is not None and use_sample_depth:
            d_from, d_to, d_src = res.depth_from, res.depth_to, "sample_id"
        elif res.status == "NO_HOLE" and use_sample_depth:
            m = _PURE_DEPTH.match(sample)
            if m:
                d_from = parse_number(m.group(1).replace(",", "."))
                d_to = parse_number(m.group(2).replace(",", ".")) if m.group(2) else None
                d_src = "sample_id"
    else:
        res = None
    if row_hole:
        canon = canon_hole_id(row_hole)
        if canon in parser.known:
            return canon, "MATCHED", "hole_column", None, d_from, d_to, d_src
        sub = parser.parse(row_hole)
        if sub.status == "MATCHED":
            return sub.hole_id, "MATCHED", "hole_column", None, d_from, d_to, d_src
        return None, "UNKNOWN_HOLE", "hole_column", canon, d_from, d_to, d_src
    if res is not None and res.status == "MATCHED":
        return res.hole_id, "MATCHED", "sample_id", None, d_from, d_to, d_src
    if res is not None and res.status == "UNKNOWN_HOLE":
        return None, "UNKNOWN_HOLE", "sample_id", res.candidate, d_from, d_to, d_src
    if len(file_holes) == 1:
        return file_holes[0], "MATCHED", "file_name", None, d_from, d_to, d_src
    if len(file_holes) > 1:
        return None, "HOLE_AMBIGUOUS", "file_name", ",".join(file_holes), d_from, d_to, d_src
    if file_candidate:
        return None, "UNKNOWN_HOLE", "file_name", file_candidate, d_from, d_to, d_src
    return None, "NO_HOLE", None, None, d_from, d_to, d_src


_LABEL_COLUMNS = ("Element", "Analyte_Type", "Original_Unit", "Unit_Source", "Error_Sigma", "Value_Flag", "LOD_Flag")


def compact_labels(df: pd.DataFrame, columns=_LABEL_COLUMNS + ("Validation_Status",)) -> pd.DataFrame:
    """Low-cardinality text columns of a long value table as categoricals (1-2 bytes per value instead
    of an 8-byte pointer); the values themselves are unchanged. Used again after tables are merged."""
    for c in columns:
        if c in df.columns and not isinstance(df[c].dtype, pd.CategoricalDtype):
            df[c] = pd.Categorical(df[c].to_numpy(dtype=object, na_value=None))
    return df


def concat_compact(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """pd.concat that keeps categorical columns categorical (their categories are united first; a plain
    concat of differing categories falls back to one Python object per row)."""
    frames = [f for f in frames if len(f)]
    if len(frames) < 2:
        return frames[0] if frames else pd.DataFrame()
    cols = [c for c in frames[0].columns
            if all(c in f.columns and isinstance(f[c].dtype, pd.CategoricalDtype) for f in frames)]
    if cols:
        frames = [f.copy(deep=False) for f in frames]
        for c in cols:
            cats = sorted({x for f in frames for x in f[c].cat.categories}, key=str)
            for f in frames:
                f[c] = f[c].cat.set_categories(cats)
    return pd.concat(frames, ignore_index=True)


class _ValueBuilder:
    """The long value table (one row per reading x analyte) built column by column in compact arrays:
    float64 numbers, integer codes for repeated labels and the reading's row number - never a Python
    object per number or a list of row dicts (v4.8 memory: 15,000 readings x 56 elements is ~850,000
    values). Nothing is rounded, dropped or merged: the stored values are exactly those of v4.7."""

    def __init__(self) -> None:
        self.rows: list[tuple[int, int]] = []  # (first reading row, number of rows) per column
        self.codes: dict[str, list[np.ndarray]] = {c: [] for c in _LABEL_COLUMNS}  # per-cell labels (int16)
        self.const: dict[str, list[int]] = {"Element": [], "Analyte_Type": [], "Error_Sigma": []}  # per column
        self.labels: dict[str, dict] = {c: {} for c in _LABEL_COLUMNS}
        self.original: list[list] = []        # the original cell: its number, or its text
        self.nums: dict[str, list[np.ndarray]] = {c: [] for c in ("Normalized_Value_ppm", "Measurement_Error",
                                                                  "Detection_Limit")}

    def _code(self, col: str, value) -> int:
        lab = self.labels[col]
        c = lab.get(value)
        if c is None:
            if len(lab) >= 32000:  # labels are units, flags, analytes: never this many
                raise ValueError(f"too many distinct {col} labels")
            c = lab[value] = len(lab)
        return c

    def add_column(self, t, el, adapter, vp: ValueParser, cells, err_cells, lod_cells, sigma, override,
                   units_col, table_unit, base: int) -> None:
        n = len(cells)
        ppm = np.full(n, np.nan)
        err = np.full(n, np.nan)
        dlim = np.full(n, np.nan)
        unit_c = np.empty(n, dtype=np.int16)
        usrc_c = np.empty(n, dtype=np.int16)
        flag_c = np.empty(n, dtype=np.int16)
        lodf_c = np.empty(n, dtype=np.int16)
        orig: list = [None] * n
        unit_cache: dict = {}
        for i, raw in enumerate(cells):
            pv = vp.parse(raw)
            if override:
                unit, usrc = override
            else:
                key = units_col[i]
                hit = unit_cache.get(key)
                if hit is None:
                    hit = unit_cache[key] = adapter.resolve_unit(t, el, key, table_unit)
                unit, usrc = hit
            factor = unit_factor(unit)
            if pv.value is not None and factor is not None:
                ppm[i] = pv.value * factor
            if err_cells is not None:
                ev = vp.parse(err_cells[i]).value
                if ev is not None and factor:
                    err[i] = ev * factor
            lod_v = vp.parse(lod_cells[i]).value if lod_cells is not None else None
            dl = pv.detection_limit if pv.detection_limit is not None else lod_v
            if dl is not None and factor:
                dlim[i] = dl * factor
            # the original cell: a number as read (no text copy of it), any other cell as its text
            orig[i] = raw if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
                              and pv.flag == OK) else pv.text
            unit_c[i] = self._code("Original_Unit", unit or "UNKNOWN")
            usrc_c[i] = self._code("Unit_Source", usrc)
            flag_c[i] = self._code("Value_Flag", pv.flag)
            lodf_c[i] = self._code("LOD_Flag", "BELOW_LOD" if pv.flag == BELOW_LOD else "")
        self.rows.append((base, n))
        self.const["Element"].append(self._code("Element", el.analyte))
        self.const["Analyte_Type"].append(self._code("Analyte_Type", el.analyte_type))
        self.const["Error_Sigma"].append(self._code("Error_Sigma", sigma))
        self.codes["Original_Unit"].append(unit_c)
        self.codes["Unit_Source"].append(usrc_c)
        self.codes["Value_Flag"].append(flag_c)
        self.codes["LOD_Flag"].append(lodf_c)
        self.original.append(orig)
        self.nums["Normalized_Value_ppm"].append(ppm)
        self.nums["Measurement_Error"].append(err)
        self.nums["Detection_Limit"].append(dlim)

    def frame(self, uids: np.ndarray) -> pd.DataFrame:
        if not self.rows:
            return pd.DataFrame(columns=VALUE_COLUMNS, dtype=object)
        sizes = np.array([n for _, n in self.rows], dtype=np.int64)
        total = int(sizes.sum())
        rows = np.empty(total, dtype=np.int32)
        orig = np.empty(total, dtype=object)
        pos = total
        while self.original:  # from the end, releasing each column's list once copied
            chunk = self.original.pop()
            pos -= len(chunk)
            orig[pos:pos + len(chunk)] = chunk
        pos = 0
        for b, n in self.rows:
            rows[pos:pos + n] = np.arange(b, b + n, dtype=np.int32)
            pos += n
        self.rows = []
        flag = np.concatenate(self.codes["Value_Flag"])
        # an empty cell (no value, no text) is not a value
        missing = self.labels["Value_Flag"].get(MISSING_FLAG)
        keep = np.ones(total, dtype=bool) if missing is None else ~((flag == missing) & (orig == ""))
        data: dict[str, object] = {"Reading_UID": uids[rows[keep]]}
        del rows
        for c in _LABEL_COLUMNS:
            if c in self.const:
                codes = np.repeat(np.array(self.const[c], dtype=np.int16), sizes)[keep]
            elif c == "Value_Flag":
                codes = flag[keep]
            else:
                codes = np.concatenate(self.codes[c])[keep]
            self.codes[c] = []
            data[c] = categorical_from_codes(codes, list(self.labels[c]))
        data["Original_Value"] = orig[keep]
        del orig, flag
        for c, chunks in self.nums.items():
            data[c] = np.concatenate(chunks)[keep]
            self.nums[c] = []
        # in column order, without a consolidating copy of the arrays just made
        return pd.DataFrame({c: data.pop(c) for c in VALUE_COLUMNS}, copy=False)


def categorical_from_codes(codes: np.ndarray, cats: list) -> pd.Categorical:
    """Categorical with sorted categories (sorting by it equals sorting the text); None stays missing."""
    order = sorted(range(len(cats)), key=lambda i: (cats[i] is None, str(cats[i])))
    remap = np.empty(max(1, len(cats)), dtype=np.int32)
    codes = codes.astype(np.int32, copy=False)
    names = []
    for new, old in enumerate(order):
        remap[old] = new
        names.append(cats[old])
    if names and names[-1] is None:  # missing labels (e.g. no unit source) are NaN codes
        remap[order[-1]] = -1
        names = names[:-1]
    small = np.int8 if len(names) < 127 else np.int16 if len(names) < 32000 else np.int32
    return pd.Categorical.from_codes(remap[codes].astype(small), categories=names)


def normalize_pxrf_tables(tables: list[RawTable], parser: SampleIdParser, ov: Overrides,
                          data_kind: str = "pXRF") -> tuple[pd.DataFrame, pd.DataFrame, list[Issue]]:
    from ..parsers.sample_id import _GENERIC_HOLE_RE

    issues: list[Issue] = []
    readings: list[dict] = []
    vb = _ValueBuilder()

    for t in tables:
        adapter: PXRFAdapter = select_adapter(t) if data_kind == "pXRF" else PXRFAdapter("lab", {
            "display_name": "Laboratory assay"})
        f = t.frame
        vp = ValueParser(decimal_comma="decimal_comma" in t.notes)
        name_text = t.source.full_path + " " + (t.sheet or "")
        file_holes = parser.find_holes(name_text)
        gen = _GENERIC_HOLE_RE.search(t.source.name)
        file_candidate = canon_hole_id(gen.group(0)) if gen and not file_holes else None
        if file_candidate and not parser.is_hole_like(file_candidate):
            file_candidate = None
        frange = depth_range_from_name(t.source.name)
        table_unit = adapter.table_unit(t)

        def col(std):
            src = t.std_col(std)
            return f[src].tolist() if src is not None else [None] * len(f)

        holes, samples, mids = col("Hole_ID"), col("Sample_ID"), col("Measurement_ID")
        depths, froms, tos = col("Depth_m"), col("From_m"), col("To_m")
        dates, times = col("Date"), col("Time")
        serials, methods, beams = col("Instrument_Serial"), col("Measurement_Method"), col("Beam_Status")
        units_col, stypes, instr_col = col("Units"), col("Sample_Type"), col("Instrument")
        src_rows = f["__row__"].tolist()

        uids = []
        for i in range(len(f)):
            sample = _text(samples[i])
            hole, status, hsrc, cand, d_from, d_to, d_src = _resolve_hole(
                _text(holes[i]), sample, file_holes, file_candidate, parser, ov.depth_from_sample_id)
            dval = parse_number(depths[i], vp.decimal_comma)
            fval, tval = parse_number(froms[i], vp.decimal_comma), parse_number(tos[i], vp.decimal_comma)
            if dval is not None:
                depth, d_from, d_to, d_src = dval, None, None, "depth_column"
            elif fval is not None and tval is not None:
                depth, d_from, d_to, d_src = (fval + tval) / 2.0, fval, tval, "interval_columns"
            elif fval is not None:
                depth, d_from, d_to, d_src = fval, fval, None, "from_column"
            elif d_from is not None:
                depth = d_from if d_to is None else (d_from + d_to) / 2.0
            else:
                depth = None
                d_src = None
            method = _text(methods[i])
            uid = _uid(t.source.file_id, t.sheet, src_rows[i])
            uids.append(uid)
            readings.append({
                "Reading_UID": uid, "Hole_ID": hole, "Hole_Status": status, "Hole_ID_Source": hsrc,
                "Hole_Candidate": cand, "Sample_ID": sample, "Measurement_ID": _text(mids[i]),
                "Depth_m": depth, "Depth_From": d_from, "Depth_To": d_to, "Depth_Source": d_src,
                "Measurement_Time": _timestamp(dates[i], times[i]),
                "Instrument": _text(instr_col[i]) or adapter.display_name,
                "Instrument_Profile": adapter.profile_name, "Instrument_Serial": _text(serials[i]),
                "Measurement_Method": method or "UNSPECIFIED",
                "Beam_Status": adapter.beam(beams[i], method, t.source.name),
                "Sample_Type_Raw": _text(stypes[i]),
                "Sample_Has_Hole": bool(sample) and parser.parse(sample).status == "MATCHED",
                "Source_File_ID": t.source.file_id,
                "Source_File_Name": t.source.full_path, "Source_Sheet": t.sheet, "Source_Row": src_rows[i],
                "File_Depth_Min": frange[0] if frange else None, "File_Depth_Max": frange[1] if frange else None,
                "Data_Kind": data_kind,
            })

        errors = {e.analyte: e for e in t.element_columns if e.role == "error"}
        lods = {e.analyte: e for e in t.element_columns if e.role == "lod"}
        base = len(readings) - len(f)  # reading row of this table's first row
        for el in t.value_elements():
            cells = f[el.column].tolist()
            err_cells = f[errors[el.analyte].column].tolist() if el.analyte in errors else None
            lod_cells = f[lods[el.analyte].column].tolist() if el.analyte in lods else None
            sigma = errors[el.analyte].sigma if el.analyte in errors else None
            override = ov.unit_for(t.source, el.analyte, t.instrument_profile)
            vb.add_column(t, el, adapter, vp, cells, err_cells, lod_cells, sigma, override, units_col, table_unit,
                          base)

    rdf = pd.DataFrame(readings, columns=READING_COLUMNS, dtype=object)
    readings.clear()
    rdf["Source_Row"] = pd.to_numeric(rdf["Source_Row"], errors="coerce").astype("Int64")
    for c in ("Depth_m", "Depth_From", "Depth_To", "File_Depth_Min", "File_Depth_Max"):
        rdf[c] = pd.to_numeric(rdf[c], errors="coerce")
    vdf = vb.frame(rdf["Reading_UID"].to_numpy(dtype=object))

    unknown = vdf[(vdf["Original_Unit"] == "UNKNOWN") & (vdf["Value_Flag"] == OK)]
    if len(unknown):
        files = rdf.set_index("Reading_UID").loc[unknown["Reading_UID"].unique(), "Source_File_Name"].unique()
        for fn in files:
            issues.append(Issue("WARNING", "UNIT_UNKNOWN",
                                "Concentration unit not stated in the export; values kept as original and NOT "
                                "converted or merged with ppm data. Confirm the unit in the schema mapping.",
                                source=str(fn)))
    return rdf, vdf, issues


def unit_hints(rdf: pd.DataFrame, vdf: pd.DataFrame) -> list[dict]:
    """For UNKNOWN-unit values, compare magnitudes with known-unit readings of the same
    hole and element. Reported as a hint for a person to confirm; never applied."""
    if vdf.empty:
        return []
    ok = vdf["Value_Flag"] == OK
    unk_mask = ok & (vdf["Original_Unit"] == "UNKNOWN")
    if not unk_mask.any():
        return []
    # only the elements that have unknown-unit values (no copy of the whole value table)
    els = set(vdf.loc[unk_mask, "Element"].astype(str))
    sub = vdf.loc[ok & vdf["Element"].astype(str).isin(els),
                  ["Reading_UID", "Element", "Original_Unit", "Original_Value", "Normalized_Value_ppm"]]
    merged = sub.merge(rdf[["Reading_UID", "Hole_ID", "Source_File_Name"]], on="Reading_UID")
    merged["Element"] = merged["Element"].astype(str)
    merged["_raw"] = merged["Original_Value"].map(parse_number)
    unk = merged[merged["Original_Unit"] == "UNKNOWN"]
    known = merged[merged["Original_Unit"] != "UNKNOWN"]
    hints = []
    for (fn, el), g in unk.groupby(["Source_File_Name", "Element"], observed=True):
        ref = known[(known["Element"] == el) & (known["Hole_ID"].isin(g["Hole_ID"].dropna().unique()))]
        if ref.empty:
            ref = known[known["Element"] == el]
        if ref.empty or g["_raw"].median() <= 0:
            continue
        ratio = float(ref["Normalized_Value_ppm"].median()) / float(g["_raw"].median())
        suggestion = None
        if 3000 <= ratio <= 30000:
            suggestion = "percent"
        elif 0.3 <= ratio <= 3:
            suggestion = "ppm"
        hints.append({"file": fn, "element": el, "unknown_median": float(g["_raw"].median()),
                      "reference_median_ppm": float(ref["Normalized_Value_ppm"].median()),
                      "ratio": round(ratio, 3), "suggested_unit_to_confirm": suggestion})
    return hints
