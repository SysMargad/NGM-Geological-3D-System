"""What a project scan reads, decided from folder and file names (metadata only).

One Google Drive folder link is the input: a whole master project or one of its parts (for
example the geological data acquisition folder). Folders are given a tier:

  0  priority   drilling (collar, downhole survey, pXRF), drone/UAV (DEM, DTM, DSM, orthophoto),
                raw spatial data - listed first; everything inside is kept as usual
  1  neutral    folders whose purpose the name does not tell - listed and kept as usual
  2  other      other acquisition topics (mapping, trenching, geochemistry, geophysics, remote
                sensing, photos, reports...) - listed (metadata), but only files whose name or
                folder is relevant to drillholes or terrain are kept; the rest is counted and named
                in the discovery report, never downloaded
  -  skipped    administration, budget, commercial... - never entered (terrain.classify)

Nothing is hardcoded per project: the keywords are configuration (`discovery` in system.yaml)."""

from __future__ import annotations

from .. import config
from ..models import SourceFile
from ..terrain.classify import _has_keyword, _tokens, descend_folder, keep_file

TIER_PRIORITY, TIER_NEUTRAL, TIER_OTHER = 0, 1, 2


def _cfg() -> dict:
    return config.system().get("discovery", {})


def own_tier(name: str) -> int:
    toks = _tokens(name)
    cfg = _cfg()
    if _has_keyword(toks, cfg.get("other_acquisition_keywords", [])):
        return TIER_OTHER
    if _has_keyword(toks, cfg.get("priority_folder_keywords", [])):
        return TIER_PRIORITY
    return TIER_NEUTRAL


def folder_tier(name: str, parent_tier: int | None) -> int:
    """Tier of a folder from its own name and its parent's tier. The folder the link points to
    (parent_tier None) is never 'other': the user chose it."""
    own = own_tier(name)
    if parent_tier is None:
        return TIER_PRIORITY if own == TIER_PRIORITY else TIER_NEUTRAL
    if own == TIER_PRIORITY:
        return TIER_PRIORITY
    if parent_tier == TIER_PRIORITY:
        return TIER_OTHER if own == TIER_OTHER else TIER_PRIORITY
    if own == TIER_OTHER or parent_tier == TIER_OTHER:
        return TIER_OTHER
    return TIER_NEUTRAL


def relevant_file(sf: SourceFile) -> bool:
    """A file in an 'other acquisition' folder is still read when its name or one of its folders
    (below the linked folder) names it as drillhole or terrain data - e.g. a collar table or a
    DEM kept under 'Geophysics', or hole logs under 'Drilling/Reports/2026'."""
    kws = _cfg().get("relevant_file_keywords", [])
    stem = sf.name.rsplit(".", 1)[0] if "." in sf.name else sf.name
    folders = [p for p in (sf.path or "").split("/") if p]
    return _has_keyword(_tokens(stem), kws) or any(_has_keyword(_tokens(f), kws) for f in folders)


class ScanScope:
    """The default scan policy used by the engine."""

    def descend(self, path: str) -> bool:
        return descend_folder(path)

    def tier(self, name: str, parent_tier: int | None) -> int:
        return folder_tier(name, parent_tier)

    def keep(self, sf: SourceFile, tier: int) -> bool:
        if not keep_file(sf):
            return False
        return tier != TIER_OTHER or relevant_file(sf)
