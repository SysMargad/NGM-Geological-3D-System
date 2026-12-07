"""pXRF instrument adapters.

The generic adapter handles any wide export (one row per reading, one column per
analyte). Instrument subclasses only override quirks (unit policy, beam/method parsing).
Add a new instrument by adding a profile in config/instrument_profiles.yaml and, only if
needed, a subclass registered with register_adapter().
"""

from __future__ import annotations

import re
from typing import Any

from .. import config
from ..discovery.schema import normalize_header
from ..models import ElementColumn, RawTable
from .values import unit_in_text, unit_key


class PXRFAdapter:
    name = "generic"
    # Order in which explicit unit sources are consulted.
    unit_order: tuple[str, ...] = ("units_row", "header", "units_column", "preamble")

    def __init__(self, profile_name: str, profile: dict):
        self.profile_name = profile_name
        self.profile = profile
        self.display_name = profile.get("display_name", profile_name)

    # ---------------------------------------------------------------- units
    def table_unit(self, table: RawTable) -> str | None:
        """A unit stated once for the whole table (preamble text such as 'Units: ppm')."""
        for line in table.preamble:
            m = re.search(r"(?:units?|нэгж)\s*[:=]\s*([^\s,;]+)", line, re.IGNORECASE)
            if m and unit_key(m.group(1)):
                return unit_key(m.group(1))
        return None

    def resolve_unit(self, table: RawTable, elem: ElementColumn, row_unit_text: Any,
                     table_unit: str | None) -> tuple[str | None, str]:
        for source in self.unit_order:
            if source == "units_row" and elem.column in table.units_row:
                return table.units_row[elem.column], "units_row"
            if source == "header" and elem.unit_hint:
                return elem.unit_hint, "header"
            if source == "units_column" and row_unit_text not in (None, ""):
                uk = unit_key(row_unit_text) or unit_in_text(str(row_unit_text))
                if uk:
                    return uk, "units_column"
            if source == "preamble" and table_unit:
                return table_unit, "preamble"
        return None, "none"

    # ---------------------------------------------------------------- method / beam
    def beam(self, beam_cell: Any, method: str | None, file_name: str) -> str | None:
        if beam_cell not in (None, "") and str(beam_cell).strip():
            text = str(beam_cell).strip()
            m = re.search(r"(\d)", text)
            return f"{m.group(1)}-beam" if m and len(text) <= 12 else text
        for text in (method or "", file_name or ""):
            m = re.search(r"(\d)\s*[-_ ]?\s*beam", text, re.IGNORECASE)
            if m:
                return f"{m.group(1)}-beam"
        return None


class VantaAdapter(PXRFAdapter):
    name = "vanta"
    # Vanta states units per reading in a "Units" column.
    unit_order = ("units_column", "units_row", "header", "preamble")


class BrukerAdapter(PXRFAdapter):
    name = "bruker"
    # Bruker exports frequently omit units: only explicit statements are accepted.
    unit_order = ("header", "units_row", "units_column", "preamble")


_ADAPTERS: dict[str, type[PXRFAdapter]] = {
    "generic": PXRFAdapter,
    "vanta": VantaAdapter,
    "bruker": BrukerAdapter,
}


def register_adapter(name: str, cls: type[PXRFAdapter]) -> None:
    _ADAPTERS[name] = cls


def profile_score(table: RawTable, profile: dict) -> int:
    cols = {normalize_header(c) for c in table.frame.columns}
    raw_cols = [str(c) for c in table.frame.columns]
    text = " ".join([table.source.path, table.source.name, table.sheet or ""] + table.preamble[:5]).lower()
    score = 0
    score += sum(1 for c in profile.get("columns_any", []) if normalize_header(c) in cols)
    for pat in profile.get("header_patterns", []):
        if any(re.search(pat, c) for c in raw_cols):
            score += 1
    if any(re.search(rf"(?<![a-z]){re.escape(t.lower())}(?![a-z])", text) for t in profile.get("text_any", [])):
        score += 3
    return score


def select_adapter(table: RawTable) -> PXRFAdapter:
    profiles = (config.instruments().get("profiles") or {})
    best_name, best_score = "generic", -1
    for name, prof in profiles.items():
        if name == "generic":
            continue
        s = profile_score(table, prof)
        if s >= int(prof.get("min_score", 3)) and s > best_score:
            best_name, best_score = name, s
    prof = profiles.get(best_name, {"adapter": "generic", "display_name": "Generic pXRF export"})
    cls = _ADAPTERS.get(prof.get("adapter", "generic"), PXRFAdapter)
    table.instrument_profile = best_name
    return cls(best_name, prof)
