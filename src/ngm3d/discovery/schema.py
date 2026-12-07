"""Schema detection: header normalisation, alias matching, element/oxide columns.

Elements are recognised from the periodic table (Na..U, excluding noble gases and
short-lived radionuclides), so any element an instrument reports is picked up without
a hardcoded analyte list.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable

from .. import config
from ..models import ElementColumn
from ..parsers.values import unit_in_text

_ALL_SYMBOLS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br "
    "Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho "
    "Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U").split()
_NOT_ANALYTES = {"H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Ne", "Ar", "Kr", "Xe", "Tc", "Pm",
                 "Po", "At", "Rn", "Fr", "Ra", "Ac", "Pa"}
ELEMENTS = tuple(s for s in _ALL_SYMBOLS if s not in _NOT_ANALYTES)
_ELEMENT_SET = set(ELEMENTS)
_UPPER_TO_SYMBOL = {s.upper(): s for s in ELEMENTS}
_OXIDE_RE = re.compile(r"^([A-Z][a-z]?)(\d*)O(\d*)(T|\(T\)|t)?$")
_HEAD_RE = re.compile(r"^\s*(?P<sym>[A-Za-z]{1,2}(?:\d*O\d*(?:T|\(T\))?)?)(?=$|[\s_\-\(\[\./%:+±σ])(?P<rest>.*)$")
_STRIP_TRAILING = {"m", "м", "deg", "degrees", "meter", "meters", "metre", "metres", "utm"}


def normalize_header(text) -> str:
    if text is None:
        return ""
    s = str(text)
    s = s.replace("№", " no ").replace("#", " no ").replace("°", " ").replace("º", " ")
    s = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", s)
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[^0-9a-zа-яөү]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_symbol(token: str) -> str | None:
    """'Fe' -> 'Fe'; 'FE' -> 'Fe'; 'Fe2O3' -> 'Fe2O3' (oxide); otherwise None."""
    if token in _ELEMENT_SET:
        return token
    if token.isupper() and token in _UPPER_TO_SYMBOL and len(token) == 2:
        return _UPPER_TO_SYMBOL[token]
    m = _OXIDE_RE.match(token)
    if m and m.group(1) in _ELEMENT_SET:
        return f"{m.group(1)}{m.group(2)}O{m.group(3)}"
    if token.isupper():  # SIO2 -> SiO2
        m2 = re.match(r"^([A-Z]{1,2}?)(\d*)O(\d*)$", token)
        if m2:
            sym = _UPPER_TO_SYMBOL.get(m2.group(1))
            if sym:
                return f"{sym}{m2.group(2)}O{m2.group(3)}"
    return None


def is_oxide(analyte: str) -> bool:
    return analyte not in _ELEMENT_SET and bool(re.search(r"O\d*$", analyte))


class SchemaMatcher:
    def __init__(self, aliases_cfg: dict | None = None):
        cfg = aliases_cfg or config.aliases()
        self.strong: dict[str, str] = {}
        self.weak: dict[str, str] = {}
        for std, spec in (cfg.get("columns") or {}).items():
            for a in spec.get("strong", []) or []:
                self.strong.setdefault(normalize_header(a), std)
            for a in spec.get("weak", []) or []:
                self.weak.setdefault(normalize_header(a), std)
        ec = cfg.get("element_columns") or {}
        self.value_suffixes = {normalize_header(s) for s in ec.get("value_suffixes", [])}
        self.error_suffixes = {normalize_header(s) for s in ec.get("error_suffixes", [])}
        self.lod_suffixes = {normalize_header(s) for s in ec.get("lod_suffixes", [])}
        self.ignore = {normalize_header(s) for s in ec.get("ignore", [])}

    # ----------------------------------------------------------- aliases
    def match(self, header) -> tuple[str, str] | None:
        norm = normalize_header(header)
        if not norm:
            return None
        candidates = [norm]
        parts = norm.split(" ")
        while len(parts) > 1 and parts[-1] in _STRIP_TRAILING:
            parts = parts[:-1]
            candidates.append(" ".join(parts))
        for c in candidates:
            if c in self.strong:
                return self.strong[c], "strong"
        for c in candidates:
            if c in self.weak:
                return self.weak[c], "weak"
        return None

    # ----------------------------------------------------------- elements
    def parse_element(self, header) -> ElementColumn | None:
        if header is None:
            return None
        raw = str(header).strip()
        if not raw or normalize_header(raw) in self.ignore:
            return None
        m = _HEAD_RE.match(raw)
        if not m:
            return None
        token, rest = m.group("sym"), m.group("rest")
        sym = canonical_symbol(token)
        if sym is None:
            # all-lowercase exact symbol, e.g. "fe"
            if raw == token and len(token) == 2 and token.capitalize() in _ELEMENT_SET:
                sym = token.capitalize()
            else:
                return None
        rest_raw = rest.replace("±", " +/- ").replace("σ", " sigma ")
        rest_norm = normalize_header(rest_raw.replace("+/-", " err "))
        sigma = None
        sm = re.search(r"([123])\s*(?:s|sigma|sd)\b", rest_norm)
        if sm:
            sigma = f"{sm.group(1)}s"
        words = set(rest_norm.split()) if rest_norm else set()
        if "+/-" in rest_raw or words & {"err", "error", "sigma", "sd", "stdev", "std", "unc", "uncertainty"} \
                or rest_norm in self.error_suffixes:
            role = "error"
        elif rest_norm in self.lod_suffixes or words & {"lod", "mdl", "lld"}:
            role = "lod"
        else:
            leftover = rest_norm
            for suf in sorted(self.value_suffixes, key=len, reverse=True):
                leftover = re.sub(rf"\b{re.escape(suf)}\b", " ", leftover)
            leftover = re.sub(r"\b(mg|kg|g|t|ug|wt|ppb|ppm|pct|percent)\b", " ", leftover).strip()
            if leftover:
                return None
            role = "value"
        analyte_type = "OXIDE" if is_oxide(sym) else "ELEMENT"
        unit = unit_in_text(rest) if role in ("value", "lod") else None
        return ElementColumn(column=raw, analyte=sym, analyte_type=analyte_type, role=role,
                             unit_hint=unit, sigma=sigma)

    # ----------------------------------------------------------- whole header row
    def map_columns(self, headers: Iterable[str]) -> tuple[dict[str, str], dict[str, str], list[ElementColumn]]:
        headers = [h for h in headers if h is not None]
        raw_set = {str(h).strip() for h in headers}
        has_x = bool(raw_set & {"X", "x", "Х", "х"})
        elements: dict[str, ElementColumn] = {}
        alias: dict[str, tuple[str, str]] = {}
        for h in headers:
            el = self.parse_element(h)
            am = self.match(h)
            if am and am[1] == "strong":
                alias[h] = am
                continue
            if el is not None:
                if el.analyte == "Y" and el.role == "value" and has_x and not any(
                        (e := self.parse_element(o)) is not None and e.analyte == "Y" and e.role == "error"
                        for o in headers):
                    alias[h] = ("Northing", "weak")
                    continue
                elements[h] = el
                continue
            if am:
                alias[h] = am
        column_map: dict[str, str] = {}
        strength: dict[str, str] = {}
        used: set[str] = set()
        for level in ("strong", "weak"):
            for h in headers:
                if h in alias and alias[h][1] == level and alias[h][0] not in used:
                    column_map[h] = alias[h][0]
                    strength[h] = level
                    used.add(alias[h][0])
        return column_map, strength, list(elements.values())

    def header_score(self, cells: Iterable) -> float:
        score = 0.0
        for c in cells:
            if c is None or (isinstance(c, float) and c != c):
                continue
            if isinstance(c, (int, float)):
                continue
            text = str(c).strip()
            if not text or len(text) > 60:
                continue
            am = self.match(text)
            if am and am[1] == "strong":
                score += 1.0
                continue
            el = self.parse_element(text)
            if el is not None:
                score += 1.0 if el.role == "value" else 0.5
                continue
            if am:
                score += 0.3
        return score


@lru_cache(maxsize=1)
def default_matcher() -> SchemaMatcher:
    return SchemaMatcher()
