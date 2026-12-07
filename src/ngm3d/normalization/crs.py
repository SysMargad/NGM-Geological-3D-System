"""CRS detection. An EPSG code is reported only when the source states it explicitly or
states datum + UTM zone + hemisphere unambiguously. Otherwise the CRS is UNKNOWN and
coordinates are displayed in their source units without reprojection."""

from __future__ import annotations

import re
from typing import Iterable

_EPSG = re.compile(r"\bepsg\s*[:#]?\s*(\d{4,5})\b", re.IGNORECASE)
_UTM = re.compile(r"\butm\b[^0-9]{0,12}(\d{1,2})\s*([NS])?\b", re.IGNORECASE)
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
