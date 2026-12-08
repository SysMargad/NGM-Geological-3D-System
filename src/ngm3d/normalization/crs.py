"""CRS detection. An EPSG code is reported only when the source states it explicitly or
states datum + UTM zone + hemisphere unambiguously. Otherwise the CRS is UNKNOWN and
coordinates are displayed in their source units without reprojection."""

from __future__ import annotations

import re
from typing import Iterable

# v4.6: also inside names and headers ("..._EPSG32649_...", "X (UTM49N)", "UTM zone 49 N")
_EPSG = re.compile(r"(?<![a-z0-9])epsg\s*[:#_\-]?\s*(\d{4,5})(?!\d)", re.IGNORECASE)
_UTM = re.compile(r"(?<![a-z])utm[\s_\-]*(?:zone|бүс)?[^0-9a-z]{0,6}(\d{1,2})\s*([NS])?(?![a-z0-9])", re.IGNORECASE)
_TEXT = re.compile(r"epsg|utm|wgs\s*-?\s*84|coordinate\s*system|координат", re.IGNORECASE)


def crs_lines(rows: list, limit: int = 8) -> list[str]:
    """Cells of a sheet that talk about the coordinate system (e.g. a metadata / notes sheet)."""
    out: list[str] = []
    for r in rows[:60]:
        for v in r or []:
            if isinstance(v, str) and 3 <= len(v) <= 300 and _TEXT.search(v):
                out.append(v.strip())
                if len(out) >= limit:
                    return out
    return out
_WGS84 = re.compile(r"wgs\s*-?\s*84", re.IGNORECASE)


def detect_crs(texts: Iterable[str], override: dict | None = None) -> dict:
    if override:
        return {"status": "CONFIRMED_BY_USER", "text": override.get("text"), "epsg": override.get("epsg"),
                "confirmed_by": override.get("confirmed_by"), "evidence": []}
    evidence, epsgs, utm = [], set(), set()
    wgs = False
    for t in texts:
        if not t:
            continue
        s = str(t)
        found = False
        for m in _EPSG.finditer(s):
            epsgs.add(int(m.group(1)))
            found = True
        for m in _UTM.finditer(s):
            utm.add((int(m.group(1)), (m.group(2) or "").upper()))
            found = True
        if _WGS84.search(s):
            wgs = True
            found = True
        if found and len(evidence) < 10:
            evidence.append(s[:200])
    if len(epsgs) == 1:
        code = next(iter(epsgs))
        return {"status": "STATED_IN_SOURCE", "epsg": code, "text": f"EPSG:{code}", "evidence": evidence}
    if len(epsgs) > 1:
        return {"status": "CONFLICTING", "epsg": None, "text": ", ".join(f"EPSG:{c}" for c in sorted(epsgs)),
                "evidence": evidence}
    if len(utm) == 1:
        zone, hemi = next(iter(utm))
        text = f"{'WGS 84 / ' if wgs else ''}UTM zone {zone}{hemi}"
        epsg = (32600 if hemi == "N" else 32700) + zone if (wgs and hemi and 1 <= zone <= 60) else None
        return {"status": "STATED_IN_SOURCE" if epsg else "PARTIAL", "epsg": epsg, "text": text,
                "evidence": evidence}
    if len(utm) > 1:
        return {"status": "CONFLICTING", "epsg": None,
                "text": ", ".join(f"UTM {z}{h}" for z, h in sorted(utm)), "evidence": evidence}
    return {"status": "UNKNOWN", "epsg": None, "text": None, "evidence": evidence}
