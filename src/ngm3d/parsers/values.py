"""Cell value parsing: numbers, LOD tokens, units.

Rules (config/qaqc_rules.yaml):
* "<LOD", "ND", "N/A", "Blank", "Missing"... are never turned into 0.
* "<5" keeps 5 as the detection limit, value = None.
* Negative concentrations are flagged NEGATIVE_VALUE (value kept only as original text).
* Units are converted only when explicitly known: 1 % = 10,000 ppm, 1 ppm = 1 mg/kg.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from functools import lru_cache

from .. import config

OK = "OK"
BELOW_LOD = "BELOW_LOD"
MISSING = "MISSING"
ABOVE_RANGE = "ABOVE_RANGE"
NEGATIVE_VALUE = "NEGATIVE_VALUE"
NON_NUMERIC = "NON_NUMERIC"

_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


@dataclass(frozen=True)
class ParsedValue:
    value: float | None
    flag: str
    detection_limit: float | None = None
    text: str = ""


def _clean_number_text(s: str, decimal_comma: bool | None) -> str:
    s = s.strip().replace(" ", "").replace(" ", "").replace("−", "-")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # 1.234,5 (European)
            s = s.replace(".", "").replace(",", ".")
        else:  # 1,234.5
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if decimal_comma or (len(parts) == 2 and len(parts[1]) != 3):
            s = s.replace(",", ".") if len(parts) == 2 else s
        elif not decimal_comma and all(len(p) == 3 for p in parts[1:]):
            s = s.replace(",", "")  # thousands separators
    return s


def parse_number(raw, decimal_comma: bool | None = None) -> float | None:
    """Plain numeric parsing (coordinates, depths, angles). None if not a number."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(raw, (dt.date, dt.datetime, dt.time)):
        return None
    try:  # numpy scalars
        import numpy as np

        if isinstance(raw, np.generic):
            v = float(raw)
            return None if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return None
    s = _clean_number_text(str(raw), decimal_comma)
    s = re.sub(r"(?i)(m|м|°|deg)$", "", s)
    if _NUM_RE.match(s):
        v = float(s)
        return None if math.isnan(v) or math.isinf(v) else v
    return None


class ValueParser:
    """Concentration-cell parser using the configured token lists."""

    def __init__(self, decimal_comma: bool | None = None):
        rules = config.qaqc()
        tokens = rules.get("value_tokens", {})
        self.lod_tokens = {t.strip().lower() for t in tokens.get("below_lod", [])}
        self.missing_tokens = {t.strip().lower() for t in tokens.get("missing", [])}
        self.decimal_comma = decimal_comma
        self._cache: dict[tuple, ParsedValue] = {}

    def parse(self, raw) -> ParsedValue:
        if raw is None:
            return ParsedValue(None, MISSING, None, "")
        if isinstance(raw, float) and math.isnan(raw):
            return ParsedValue(None, MISSING, None, "")
        key = (type(raw).__name__, str(raw))
        hit = self._cache.get(key)
        if hit is None:
            hit = self._parse(raw)
            if len(self._cache) < 200_000:
                self._cache[key] = hit
        return hit

    def _parse(self, raw) -> ParsedValue:
        text = str(raw).strip()
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            v = float(raw)
            if math.isnan(v) or math.isinf(v):
                return ParsedValue(None, MISSING, None, text)
            if v < 0:
                return ParsedValue(None, NEGATIVE_VALUE, None, text)
            return ParsedValue(v, OK, None, text)
        low = re.sub(r"\s+", " ", text.lower())
        if low in self.missing_tokens:
            return ParsedValue(None, MISSING, None, text)
        if low in self.lod_tokens or low.replace(" ", "") in self.lod_tokens:
            return ParsedValue(None, BELOW_LOD, None, text)
        m = re.match(r"^<\s*=?\s*(.+)$", low)
        if m:
            lim = parse_number(m.group(1), self.decimal_comma)
            return ParsedValue(None, BELOW_LOD, lim, text)
        m = re.match(r"^>\s*=?\s*(.+)$", low)
        if m:
            lim = parse_number(m.group(1), self.decimal_comma)
            return ParsedValue(None, ABOVE_RANGE, lim, text)
        v = parse_number(text, self.decimal_comma)
        if v is None:
            return ParsedValue(None, NON_NUMERIC, None, text)
        if v < 0:
            return ParsedValue(None, NEGATIVE_VALUE, None, text)
        return ParsedValue(v, OK, None, text)


# ---------------------------------------------------------------------- units
@lru_cache(maxsize=None)
def _unit_table() -> tuple[tuple[str, str, float], ...]:
    out = []
    for key, spec in (config.aliases().get("units") or {}).items():
        for tok in spec.get("tokens", []):
            out.append((str(tok).lower().replace(" ", ""), key, float(spec["factor_to_ppm"])))
    # Longest tokens first so "wt%" wins over "%".
    return tuple(sorted(out, key=lambda t: -len(t[0])))


def unit_key(text) -> str | None:
    """Map a unit string ("ppm", "wt%", "mg/kg"...) to ppm | percent | ppb, else None."""
    if text is None:
        return None
    s = str(text).strip().lower().replace(" ", "").strip("()[]{}")
    if not s:
        return None
    for tok, key, _ in _unit_table():
        if s == tok:
            return key
    return None


def unit_in_text(text: str) -> str | None:
    """Find a unit token inside a longer text such as 'Cu ppm', 'Fe (%)' or 'Fe wt %'."""
    spaced = re.sub(r"\s+", " ", str(text).lower())
    compact = spaced.replace(" ", "")
    for tok, key, _ in _unit_table():
        if tok == "%":
            if "%" in compact:
                return key
            continue
        pat = rf"(?<![a-zа-я]){re.escape(tok)}(?![a-zа-я])"
        # word boundaries are checked with spaces kept ("cu ppm"); multi-part tokens such as
        # "mg/kg" or "wt%" may also be written with inner spaces ("mg / kg").
        if re.search(pat, spaced) or (not tok.isalpha() and re.search(pat, compact)):
            return key
    return None


def unit_factor(key: str | None) -> float | None:
    if key is None:
        return None
    for _, k, factor in _unit_table():
        if k == key:
            return factor
    return None


def sig_round(v: float | None, digits: int = 4) -> float | None:
    """Round to significant digits (used to compare exports with different precision)."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if v == 0:
        return 0.0
    return round(v, digits - int(math.floor(math.log10(abs(v)))) - 1)
