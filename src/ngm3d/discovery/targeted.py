"""Targeted discovery (v4.4): find the drillhole data first, terrain afterwards.

One folder link is the input - a master project, a Geological Data Acquisition folder or a
drilling folder. Scanning a whole acquisition hierarchy before showing anything is what made
large projects exceed the job time limit, so the scan is planned from folder names (metadata):

  1. Is the linked folder itself a drilling folder? Its name says so, or its own content does
     (collar / pXRF / survey tables right there, sub-folders named pXRF / Collar / Survey, or
     several sub-folders named like drillholes). Then it is read as a whole (as in v4.3), with
     terrain-named sub-folders (Drone, DEM, Ortho...) deferred to the terrain stage.
  2. Otherwise container folders are listed level by level (at most `locate_depth` levels and
     `locate_max_folders` folders) to locate:
        drilling folders   (9. Drilling, Өрөмдлөг...)      -> read first: the drillhole model
        terrain folders    (6. Drone, DEM, Ortho, LiDAR...) -> listed after the model, rasters only
        raw spatial data   (0. Raw_Data...)                 -> listed after drone folders, rasters only
        other topics       (Mapping, Geophysics, Geochemistry, Laboratory, Trenching, reports...)
                           -> not entered; named in the discovery report
        administration     (budget, contracts...)           -> never entered
  3. When no drilling folder is found, the linked folder is scanned in full (v4.3 behaviour),
     still with terrain folders deferred and the stage time budget.

Nothing here names a project: every keyword is configuration (`discovery.targeted`)."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .. import config
from ..connectors.base import SourceAccessError
from ..connectors.drive_errors import FATAL_CODES, RESOLUTION, drive_link
from ..models import SourceFile, SourceRoot
from ..terrain.classify import (_has_keyword, _tokens, descend_folder, is_pointcloud, is_raster, is_sidecar,
                                is_vector, keep_file)
from ..geophysics.ip_grid import is_ip_folder
from .scope import TIER_OTHER, TIER_PRIORITY, ScanScope

DRILLING, TERRAIN, RAW, OTHER, SKIP, NEUTRAL = "drilling", "terrain", "raw", "other", "skip", "neutral"
_HOLE_FOLDER = re.compile(r"^([A-Za-zА-Яа-яӨҮөүЁё]{2,6})[\s_\-]?(\d{2,6})[A-Za-z]?$")
_NUM_PREFIX = re.compile(r"^\s*\d{1,3}\s*[.)_\-]\s*")
_STRONG_DATA = ("pxrf", "xrf", "collar", "collars", "downhole", "коллар")
_TABLE_CUES = ("collar", "collars", "pxrf", "xrf", "downhole", "drillhole", "drillholes", "borehole", "коллар")


def tcfg() -> dict:
    return config.system()["discovery"].get("targeted", {})


def folder_role(name: str) -> str:
    """What a folder name says about its content (metadata only)."""
    if not descend_folder(name):
        return SKIP
    toks = _tokens(name)
    dcfg, cfg = config.system()["discovery"], tcfg()
    if _has_keyword(toks, dcfg.get("other_acquisition_keywords", []) + cfg.get("other_topic_keywords", [])):
        return OTHER
    if _has_keyword(toks, cfg.get("drilling_folder_keywords", [])):
        return DRILLING
    if _has_keyword(toks, cfg.get("terrain_folder_keywords", [])):
        return TERRAIN
    if _has_keyword(toks, cfg.get("raw_folder_keywords", [])):
        return RAW
    return NEUTRAL


def is_terrain_file(sf: SourceFile) -> bool:
    return is_raster(sf) or is_sidecar(sf) or is_vector(sf) or is_pointcloud(sf)


def _hole_like(name: str) -> str | None:
    m = _HOLE_FOLDER.match(_NUM_PREFIX.sub("", name or "").strip())
    return m.group(1).upper() if m else None


def drilling_cues(folders: list[tuple[str, str]], files: list[SourceFile]) -> list[str]:
    """Why a folder's own content shows it is a drilling folder (empty: it does not)."""
    cues = []
    data_kw = tcfg().get("drillhole_data_keywords", [])
    named = [n for _, n in folders if _has_keyword(_tokens(n), data_kw)]
    strong = [n for n in named if _has_keyword(_tokens(n), list(_STRONG_DATA))]
    if strong or len(named) >= 2:
        cues.append("drillhole_data_folders")
    prefixes = Counter(p for p in (_hole_like(n) for _, n in folders) if p)
    if prefixes and prefixes.most_common(1)[0][1] >= 2:
        cues.append("drillhole_folders")
    tabular = set(config.system()["discovery"].get("tabular_extensions", []))
    for f in files:
        stem = f.name.rsplit(".", 1)[0] if "." in f.name else f.name
        if (f.extension in tabular or f.is_google_sheet) and _has_keyword(_tokens(stem), list(_TABLE_CUES)):
            cues.append("drillhole_tables")
            break
    return cues


@dataclass
class Plan:
    """Where the drillhole data and the terrain candidates are (folder IDs stay in memory only)."""
    mode: str = "full"  # targeted | drilling_root | full
    drilling: list[tuple[str, str]] = field(default_factory=list)  # (folder id, path)
    terrain: list[dict] = field(default_factory=list)  # {"id", "path", "role"}
    loose_files: list[SourceFile] = field(default_factory=list)  # relevant files in container folders
    other_topics: list[str] = field(default_factory=list)  # folder paths not entered (other topics)
    geophysics: list[tuple[str, str]] = field(default_factory=list)  # v5.4: IP / geophysics folders (listed later)
    unscanned: list[str] = field(default_factory=list)  # neutral folders below the locate depth/limit
    skipped: int = 0  # administration folders
    folders_listed: int = 0
    media: int = 0
    cues: list[str] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)  # containers that could not be listed
    stopped: bool = False  # the stage time budget ended the search (unscanned folders remain)

    def report(self) -> dict:
        return {"mode": self.mode, "drilling_folders": [p for _, p in self.drilling],
                "terrain_folders": [t["path"] for t in self.terrain], "other_topics": self.other_topics[:200],
                "geophysics_folders": [p for _, p in self.geophysics][:50],
                "unscanned_folders": self.unscanned[:200], "administration_skipped": self.skipped,
                "locate_folders_listed": self.folders_listed, "cues": self.cues,
                "stopped_time_budget": self.stopped}


def locate(connector, root: SourceRoot, stop: Callable[[], bool] | None = None,
           progress: Callable[[int], None] | None = None) -> Plan:
    """Plan the scan of `root` (see the module docstring). Lists container folders only."""
    plan = Plan()
    if root.kind != "folder":
        plan.mode = "full"
        return plan
    if folder_role(root.name) == DRILLING:
        plan.mode, plan.drilling, plan.cues = "drilling_root", [(root.id, "")], ["folder_name"]
        return plan
    depth_max = int(tcfg().get("locate_depth", 4))
    max_folders = int(tcfg().get("locate_max_folders", 60))
    level: list[tuple[str, str]] = [(root.id, "")]
    depth = 0
    while level:
        nxt: list[tuple[str, str]] = []
        for i, (fid, path) in enumerate(level):
            # the linked folder itself is always listed; the stage budget stops the search below it
            if plan.folders_listed >= max_folders or (plan.folders_listed and stop is not None and stop()):
                plan.stopped = plan.folders_listed < max_folders
                plan.unscanned += [p for _, p in level[i:]] + [p for _, p in nxt]
                nxt = []
                break
            try:
                listing = connector.list_folder(root, fid, path)
            except SourceAccessError as exc:
                if fid == root.id:
                    exc.detail.update(kind="folder", id=fid, name=root.name, path="", essential=True,
                                      link=drive_link(fid, True), final_status="FAILED")
                    raise
                if exc.code in FATAL_CODES:
                    raise
                d = dict(exc.detail)
                d.update(kind="folder", id=fid, name=path.rsplit("/", 1)[-1], path=path, link=drive_link(fid, True),
                         essential=True, final_status="SKIPPED", message=exc.message)
                d.setdefault("code", exc.code)
                d.setdefault("resolution", RESOLUTION.get(exc.code, ""))
                plan.issues.append(d)
                continue
            plan.folders_listed += 1
            plan.media += listing.get("media", 0)
            if progress:
                progress(plan.folders_listed)
            folders, files = listing["folders"], listing["files"]
            cues = drilling_cues(folders, files)
            if cues:  # this folder holds the drillhole data itself: read it as a whole
                plan.drilling.append((fid, path))
                plan.cues += cues
                # v5.4: its geophysics sub-folders are not read with the drillhole data - noted for the IP grids
                plan.geophysics += [(cid, f"{path}/{name}".strip("/")) for cid, name in folders
                                    if folder_role(name) == OTHER and is_ip_folder(name)]
                continue
            plan.loose_files += [f for f in files if keep_file(f) and is_terrain_file(f)]  # rasters of a container
            for cid, name in folders:
                cpath = f"{path}/{name}".strip("/")
                role = folder_role(name)
                if role == DRILLING:
                    plan.drilling.append((cid, cpath))
                elif role in (TERRAIN, RAW):
                    plan.terrain.append({"id": cid, "path": cpath, "role": role})
                elif role == OTHER:
                    plan.other_topics.append(cpath)
                    if is_ip_folder(name):
                        plan.geophysics.append((cid, cpath))
                elif role == SKIP:
                    plan.skipped += 1
                elif depth + 1 < depth_max:
                    nxt.append((cid, cpath))
                else:
                    plan.unscanned.append(cpath)
        level = nxt
        depth += 1
    if plan.drilling:
        plan.mode = "drilling_root" if plan.drilling == [(root.id, "")] else "targeted"
    else:
        plan.mode = "full"
    plan.terrain.sort(key=lambda t: (t["role"] != TERRAIN, t["path"]))
    return plan


class TargetedScope(ScanScope):
    """Drilling scan (stage A): the v4.3 scope, with terrain-named folders deferred to the terrain
    stage instead of being read now (their rasters are listed after the drillhole model)."""

    def defer(self, name: str, path: str, parent_tier: int) -> bool:
        return folder_role(name) == TERRAIN


class TerrainScope(ScanScope):
    """Terrain search (stage D): rasters, their sidecars, vectors and point clouds only; folders of
    other topics (photos, mapping, geophysics...) and administration are not entered."""

    def descend(self, path: str) -> bool:
        name = [p for p in path.split("/") if p][-1:] or [""]
        return folder_role(name[0]) not in (OTHER, SKIP)

    def tier(self, name: str, parent_tier: int | None) -> int:
        return TIER_PRIORITY

    def keep(self, sf: SourceFile, tier: int) -> bool:
        return keep_file(sf) and is_terrain_file(sf)


__all__ = ["Plan", "TargetedScope", "TerrainScope", "folder_role", "drilling_cues", "locate", "is_terrain_file",
           "TIER_OTHER", "TIER_PRIORITY", "SourceFile"]
