"""Terrain file discovery by name and folder (metadata only).

The name is a hint, never the decision: build.inspect() opens every candidate raster and checks
its content (bands, data type, sample values) before it is used as elevation or orthophoto.
Derived products (FeOx and other spectral indices, geophysics, classifications) are recognised
here so they can never become an elevation surface.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from .. import config
from ..models import SourceFile

ROLES = ("dem", "dsm", "ortho", "hillshade")
OVERRIDE_ROLES = ("dem", "dsm", "ortho", "ignore")


def tcfg() -> dict:
    return config.system().get("terrain", {})


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^0-9a-zа-яөүё]+", (text or "").lower()) if t]


def _has_keyword(tokens: list[str], keywords: list[str]) -> bool:
    joined = " " + " ".join(tokens) + " "
    for k in keywords:
        kt = _tokens(k)
        if not kt:
            continue
        if len(kt) == 1 and kt[0] in tokens:
            return True
        if len(kt) > 1 and " " + " ".join(kt) + " " in joined:
            return True
    return False


def _suffix(name: str) -> str:
    low = name.lower()
    if low.endswith(".aux.xml"):
        return ".aux.xml"
    return PurePosixPath(low).suffix


def is_raster(sf: SourceFile) -> bool:
    return _suffix(sf.name) in tcfg().get("raster_extensions", [])


def is_sidecar(sf: SourceFile) -> bool:
    low = sf.name.lower()
    return any(low.endswith(s) for s in tcfg().get("sidecar_suffixes", [])) and not is_raster(sf)


def is_vector(sf: SourceFile) -> bool:
    return _suffix(sf.name) in tcfg().get("vector_extensions", [])


def is_pointcloud(sf: SourceFile) -> bool:
    return _suffix(sf.name) in tcfg().get("pointcloud_extensions", [])


def unsupported_format(sf: SourceFile) -> str | None:
    return (tcfg().get("unsupported_formats") or {}).get(_suffix(sf.name))


def stem_tokens(sf: SourceFile) -> list[str]:
    name = sf.name
    for s in (".aux.xml",):
        if name.lower().endswith(s):
            name = name[: -len(s)]
    return _tokens(PurePosixPath(name).stem)


def is_derived(sf: SourceFile) -> bool:
    """Spectral index / geophysics / classification product by its name or its own folder."""
    kw = tcfg().get("derived_keywords", [])
    folders = [p for p in sf.path.split("/") if p][-2:]
    return (_has_keyword(stem_tokens(sf), kw) or any(_has_keyword(_tokens(f), kw) for f in folders)
            or is_geological_map(sf))


def is_geological_map(sf: SourceFile) -> bool:
    """An interpreted geological / lithological / structural map (v4.6): never an orthophoto or a
    DEM, whatever its bands. Checked on the file name and only its own folder - a parent folder such
    as "Geological data acquisition" does not make every raster in it a map."""
    gm = tcfg().get("geological_map_keywords") or {}
    folder = ([p for p in sf.path.split("/") if p] or [""])[-1]
    return _has_keyword(stem_tokens(sf), gm.get("name", [])) or _has_keyword(_tokens(folder), gm.get("folder", []))


def name_role(sf: SourceFile) -> tuple[str | None, str]:
    """(role hint, basis): basis 'name', 'folder' or ''. Derived products get 'derived'."""
    if is_derived(sf):
        return "derived", "name"
    tokens = stem_tokens(sf)
    for role in ("hillshade", "dsm", "dem", "ortho"):
        if _has_keyword(tokens, tcfg().get("role_keywords", {}).get(role, [])):
            return role, "name"
    folders = [p for p in sf.path.split("/") if p][-3:]
    for role in ("dsm", "dem", "ortho"):
        kws = tcfg().get("folder_role_keywords", {}).get(role, [])
        if any(_has_keyword(_tokens(f), kws) for f in reversed(folders)):
            return role, "folder"
    return None, ""


def siblings(files: list[SourceFile], raster: SourceFile) -> list[SourceFile]:
    """Files in the raster's own folder whose name starts with the raster's stem (sidecars:
    .ovr, .aux.xml, .tfw, .prj, ...)."""
    stem = PurePosixPath(raster.name).stem.lower()
    full = raster.name.lower()
    out = []
    for f in files:
        if f.path != raster.path or f.file_id == raster.file_id:
            continue
        low = f.name.lower()
        if low.startswith(full + ".") or low.startswith(stem + "."):
            if is_sidecar(f):
                out.append(f)
    return out


def keep_file(sf: SourceFile) -> bool:
    """What the master-project listing keeps (metadata): tables, archives, rasters and their
    sidecars, vectors, point clouds. Everything else is counted, not kept."""
    if sf.is_google_sheet:
        return True
    keep = set(config.system()["discovery"].get("keep_extensions", []))
    return _suffix(sf.name) in keep or sf.name.lower().endswith(".aux.xml")


def descend_folder(path: str) -> bool:
    """False for folders that never hold geological data (budget, finance, contracts, ...)."""
    kws = config.system()["discovery"].get("skip_folder_keywords", [])
    name = [p for p in path.split("/") if p][-1:] or [""]
    return not _has_keyword(_tokens(name[0]), kws)
