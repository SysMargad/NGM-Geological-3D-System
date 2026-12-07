"""Hole ID canonicalisation and sample-ID parsing.

Sample IDs are matched against the hole IDs known from the collar table, so formats
such as "ABDH2601_12.5", "ABDH-2601 12.5m", "NU-ABDH2601-012-013" all resolve without
a hardcoded pattern. IDs that look like a hole but match no collar are reported as
INCORRECT_HOLE_ID (never silently re-assigned).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .values import parse_number

_SEP = r"[\s_\-./]*"
_DEPTH_RE = re.compile(
    r"^[\s_\-/@:#]*(?:(?:d|depth|гүн)[\s_\-:]*)?"
    r"(?P<a>\d+(?:[.,]\d+)?)\s*(?:m|м)?"
    r"(?:\s*(?:-|–|~|to)\s*(?P<b>\d+(?:[.,]\d+)?)\s*(?:m|м)?)?"
    r"(?P<rest>.*)$", re.IGNORECASE)
_GENERIC_HOLE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,6})[\s_\-]?(\d{2,6})(?!\d)")


def canon_hole_id(value) -> str | None:
    """Uppercase, separators removed: 'abdh-2601 ' -> 'ABDH2601'."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "null"}:
        return None
    if re.fullmatch(r"\d+\.0", s):
        s = s[:-2]
    s = re.sub(r"[\s_\-./\\]+", "", s).upper()
    return s or None


def hole_prefix(hole_id: str) -> str:
    m = re.match(r"^([A-Z]+)", hole_id or "")
    return m.group(1) if m else ""


@dataclass(frozen=True)
class SampleIdResult:
    hole_id: str | None
    depth_from: float | None
    depth_to: float | None
    status: str  # MATCHED | UNKNOWN_HOLE | NO_HOLE
    candidate: str | None = None  # hole-like text that matched no collar

    @property
    def depth(self) -> float | None:
        if self.depth_from is None:
            return None
        if self.depth_to is None:
            return self.depth_from
        return (self.depth_from + self.depth_to) / 2.0


def _shape(hole: str) -> tuple[int, int]:
    m = re.match(r"^([A-Z]*)(\d*)", hole or "")
    return (len(m.group(1)), len(m.group(2))) if m else (0, 0)


def _hole_regex(canon: str) -> re.Pattern[str]:
    runs = re.findall(r"[A-Z]+|\d+", canon)
    body = _SEP.join(re.escape(r) for r in runs)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?!\d)", re.IGNORECASE)


class SampleIdParser:
    def __init__(self, known_holes: Iterable[str]):
        holes = sorted({h for h in known_holes if h}, key=len, reverse=True)
        self.known = set(holes)
        self._patterns = [(h, _hole_regex(h)) for h in holes]
        # (letters, digits) shapes of real hole IDs: a hole-like token of another shape
        # (e.g. "TEST001" when holes look like "ABDH2601") is not treated as a hole ID.
        self._shapes = {_shape(h) for h in holes}

    def is_hole_like(self, candidate: str) -> bool:
        return not self._shapes or _shape(candidate) in self._shapes

    def find_holes(self, text: str) -> list[str]:
        """All known hole IDs mentioned in a text (file names, paths)."""
        if not text:
            return []
        found = []
        for h, pat in self._patterns:
            if pat.search(text) and not any(h in f for f in found):
                found.append(h)
        return found

    def parse(self, sample_id) -> SampleIdResult:
        if sample_id is None:
            return SampleIdResult(None, None, None, "NO_HOLE")
        text = str(sample_id).strip()
        if not text:
            return SampleIdResult(None, None, None, "NO_HOLE")
        for h, pat in self._patterns:
            m = pat.search(text)
            if m:
                a, b = self._depth(text[m.end():])
                return SampleIdResult(h, a, b, "MATCHED")
        g = _GENERIC_HOLE_RE.search(text)
        if g and self.is_hole_like(canon_hole_id(g.group(0)) or ""):
            cand = canon_hole_id(g.group(0))
            a, b = self._depth(text[g.end():])
            return SampleIdResult(None, a, b, "UNKNOWN_HOLE", cand)
        return SampleIdResult(None, None, None, "NO_HOLE")

    @staticmethod
    def _depth(rest: str) -> tuple[float | None, float | None]:
        m = _DEPTH_RE.match(rest or "")
        if not m:
            return None, None
        tail = (m.group("rest") or "").strip()
        # A trailing letter-suffix like "A"/"rep" is fine; more digits mean it was not a depth.
        if re.match(r"^[\d]", tail):
            return None, None
        a = parse_number(m.group("a").replace(",", "."))
        b = parse_number(m.group("b").replace(",", ".")) if m.group("b") else None
        if a is not None and b is not None and b < a:
            return None, None
        return a, b


def depth_range_from_name(name: str) -> tuple[float, float] | None:
    """'ABDH2601_Vanta_pXRF_(20-40m).xlsx' -> (20, 40). Used only as a plausibility check."""
    # "_20-30m_CHECK": no \b after "m" ("m_" is word-word), so only require that no digit follows.
    ranges = re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*(?:m(?![a-z])|(?![\d.]))", name or "",
                        flags=re.I)
    best = None
    for a, b in ranges:
        fa, fb = float(a), float(b)
        if fb > fa and fb < 5000 and not (fa > 1900 and fb > 1900):
            lo = fa if best is None else min(best[0], fa)
            hi = fb if best is None else max(best[1], fb)
            best = (lo, hi)
    return best
