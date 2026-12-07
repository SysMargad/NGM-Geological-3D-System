"""Area (prospect) detection, data-driven.

Priority: confirmed override (by hole-ID prefix) > collar 'Area' column > the folder
directly above the hole's folder in the source tree > hole-ID prefix.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..parsers.sample_id import SampleIdParser, hole_prefix

_NUMBERING = re.compile(r"^\s*\d+\s*[.)_-]?\s*")


def clean_folder_name(name: str) -> str:
    return _NUMBERING.sub("", name or "").strip()


def areas_from_paths(paths: list[str], parser: SampleIdParser) -> dict[str, str]:
    """hole -> area name taken from the folder above the hole's own folder."""
    votes: dict[str, Counter] = defaultdict(Counter)
    for path in paths:
        folders = [p for p in path.split("/") if p][:-1]  # directories only, never the file name
        for i, part in enumerate(folders):
            holes = parser.find_holes(part)
            if not holes:
                continue
            if len(holes) == 1 and i > 0:
                candidate = clean_folder_name(folders[i - 1])
                if candidate and not parser.find_holes(candidate):
                    votes[holes[0]][candidate] += 1
            break  # only the first (outermost) hole folder counts
    return {h: c.most_common(1)[0][0] for h, c in votes.items()}


def assign_areas(holes: list[str], collar_area: dict[str, str], path_area: dict[str, str],
                 override_by_prefix: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Return hole -> (area, source)."""
    prefix_votes: dict[str, Counter] = defaultdict(Counter)
    for h, a in {**path_area, **collar_area}.items():
        prefix_votes[hole_prefix(h)][a] += 1
    out: dict[str, tuple[str, str]] = {}
    for h in holes:
        p = hole_prefix(h)
        if p in override_by_prefix:
            out[h] = (override_by_prefix[p], "override")
        elif collar_area.get(h):
            out[h] = (collar_area[h], "collar")
        elif path_area.get(h):
            out[h] = (path_area[h], "folder")
        elif prefix_votes.get(p) and len(prefix_votes[p]) == 1:
            # every other hole with this prefix sits in the same area
            out[h] = (next(iter(prefix_votes[p])), "prefix_peer")
        else:
            out[h] = (p or "UNASSIGNED", "hole_prefix")
    return out
