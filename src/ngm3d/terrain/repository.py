"""Central DEM repositories (v4.6): shared Drive folders holding elevation rasters of many projects.

The user still enters ONE project link. The server is configured with the repository folder links
(`terrain.repositories` or env `NGM_DEM_REPOSITORY_URLS` - deployment settings, never in the
code), lists them read-only (rasters and sidecars only, bounded) and keeps the rasters that belong
to the project:

* by NAME - the project's names (the linked folder, its parent folders, the leading part of the
  drilling table names) compared with the raster names after normalisation (case, spaces,
  separators, Cyrillic transliteration): "Project Name", "ProjectName", "project_name" match;
* by SPATIAL COVERAGE - a repository raster whose name matches no project is used only when its
  verified footprint contains the collars in a confirmed CRS (decided in build.py after the raster
  header is read); otherwise it is listed as not matched and never opened beyond its header.

Rasters whose names point to different projects that all match are AMBIGUOUS: none is used until
the user chooses one ("Use this DEM"). Expected properties in a raster name (EPSG code, pixel
size, vertical datum) are only claims - build.py compares them with the raster's own metadata.
Nothing here names a project."""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

from ..models import SourceFile
from .classify import is_raster, is_sidecar, tcfg

# Mongolian / Russian Cyrillic -> Latin (for name comparison only)
_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i",
    "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "ө": "u", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ү": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})
# words that never identify a project (folder structure, data types, sensors, units)
_GENERIC = {
    "geological", "geology", "data", "acquisition", "exploration", "stage", "project", "projects", "drilling",
    "drillhole", "drillholes", "drill", "hole", "holes", "dem", "dtm", "dsm", "lidar", "uav", "uavlidar", "drone",
    "ortho", "orthomosaic", "orthophoto", "survey", "surveys", "raw", "rawdata", "field", "folder", "new", "final",
    "copy", "mongolia", "repository", "central", "elevation", "terrain", "model", "models", "collar", "collars",
    "pxrf", "xrf", "vanta", "bruker", "results", "result", "integrated", "master", "database", "table", "tables",
    "sheet", "export", "processed", "processing", "planning", "planned", "historical", "area", "license",
    "licence", "deposit", "prospect", "camp", "site", "and", "the", "of", "mn", "en", "tif", "tiff", "cog",
    "epsg", "utm", "wgs", "wgs84", "baltic", "egm", "egm96", "egm2008", "msl", "res", "resolution", "m",
    "геологи", "өрөмдлөг", "төсөл", "талбай"}
_SPLIT = re.compile(r"[\s_\-.,()\[\]/]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_LEADING_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.)_\-]\s*")
_NAME_EPSG = re.compile(r"(?<![a-z0-9])epsg[\s:_\-]*(\d{4,5})(?!\d)", re.I)
_NAME_RES = re.compile(r"(?<![a-z0-9])(\d+(?:[.p]\d+)?)\s*m(?:\b|_|res|px)", re.I)
_NAME_VERTICAL = (("baltic 77", re.compile(r"baltic[\s_\-]*(19)?77", re.I)),
                  ("EGM2008", re.compile(r"egm[\s_\-]*(20)?08", re.I)),
                  ("EGM96", re.compile(r"egm[\s_\-]*96", re.I)),
                  ("ellipsoidal (WGS 84)", re.compile(r"ellipsoid", re.I)))


def repository_urls() -> list[str]:
    """Configured central DEM repository links (deployment configuration - env first)."""
    env = os.environ.get("NGM_DEM_REPOSITORY_URLS", "").strip()
    raw = re.split(r"[\s,;]+", env) if env else list(tcfg().get("repositories") or [])
    return [u for u in (x.strip() for x in raw) if u]


def translit(s: str) -> str:
    s = (s or "").lower().translate(_TRANSLIT)
    # Latin letters with accents (Mongolian romanisations: ö, ü ...) -> plain letters
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def skeleton(key: str) -> str:
    """Consonants of a compact key: tolerant of romanisation vowels (ö/o/u, ü/u, e/ei, i/ii)."""
    return re.sub(r"[aeiouy]", "", key)


def compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", translit(s))


def words(s: str) -> list[str]:
    s = _LEADING_NUMBER.sub("", s or "")
    s = _CAMEL.sub(" ", s)
    return [w for w in (translit(x) for x in _SPLIT.split(s)) if w]


def project_key(text: str) -> str:
    """The identifying part of a folder / file name: non-generic words joined ("" if none)."""
    ws = [w for w in words(text) if w not in _GENERIC and not w.isdigit() and not re.fullmatch(r"\d+[a-z]?", w)
          and not re.fullmatch(r"\d+p\d+m?|\d+m", w)]
    k = "".join(compact(w) for w in ws)
    return k if len(k) >= 5 else ""


def leading_key(name: str) -> str:
    """The project part of a raster / table name: its first separator-delimited segment(s) that are
    not generic ("Proj_Name_UAVLiDAR_DEM_0p5m.tif" -> "projname")."""
    stem = re.sub(r"\.(aux\.xml|[a-z0-9]{2,4})$", "", name or "", flags=re.I)
    segs = [s for s in re.split(r"[_\-.()\[\]]+", stem) if s]
    out = []
    for s in segs:
        c = compact(s)
        k = "" if c in _GENERIC or _NAME_EPSG.fullmatch(s) else project_key(s)
        if not k:
            if out:
                break  # the project part ends at the first sensor / product / unit word
            continue
        out.append(k)
    k = "".join(out)
    return k if len(k) >= 5 else ""


def project_aliases() -> list[list[str]]:
    """v5.0: equivalent project names from the deployment (env NGM_PROJECT_ALIASES, e.g.
    "Name A = Name A2 | Нэр А; Name B = B2") - never in this repository. A hint for discovery only: a DEM found
    through an alias is still used only after its CRS, footprint and content are verified."""
    raw = os.environ.get("NGM_PROJECT_ALIASES", "").strip()
    out = []
    for grp in re.split(r"[;\n]+", raw):
        names = [x.strip() for x in re.split(r"[=|]", grp) if x.strip()]
        if len(names) >= 2:
            out.append(names[:20])
    return out[:200]


def _key(text: str) -> str:
    return project_key(text) or (compact(text) if len(compact(text)) >= 5 else "")


def project_names(root_name: str, ancestors: list[str], table_files: list[SourceFile],
                  typed: str | None = None) -> list[dict[str, str]]:
    """Candidate project names with where they came from (the project name entered on the start
    page, the linked folder, its parent folders, the drilling table names)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(text: str, source: str, key: str) -> None:
        if key and key not in seen:
            seen.add(key)
            out.append({"name": text, "key": key, "source": source})
    if typed:
        add(typed, "project name entered", project_key(typed) or compact(typed))
    add(root_name, "linked folder", project_key(root_name))
    for i, a in enumerate(ancestors):
        add(a, f"parent folder {i + 1}", project_key(a))
    counts: dict[str, int] = {}
    for f in table_files:
        k = leading_key(f.name)
        if k:
            counts[k] = counts.get(k, 0) + 1
    for k, n in sorted(counts.items(), key=lambda kv: -kv[1])[:5]:
        if n >= 2:
            add(k, f"table file names ({n})", k)
    for grp in project_aliases():  # v5.0: the deployment's equivalent names of a recognised project
        keys = [_key(x) for x in grp]
        if any(k and k in seen for k in keys):
            for name, k in zip(grp, keys):
                add(name, "project alias (deployment setting)", k)
    return out


def name_match(raster_name: str, projects: list[dict[str, str]]) -> str | None:
    """The project key a raster name matches, or None."""
    full = compact(re.sub(r"\.(aux\.xml|[a-z0-9]{2,4})$", "", raster_name or "", flags=re.I))
    lead = leading_key(raster_name)
    for p in projects:
        k = p["key"]
        if k and (k in full or (lead and (lead == k or (len(lead) >= 6 and lead in k)))):
            return k
    return None


def similar_match(raster_name: str, projects: list[dict[str, str]]) -> str | None:
    """A project key whose consonant skeleton equals the raster's (romanisation variants such as
    "Urguu" / "Orgoo"). Never enough on its own: such a raster is used only when the collars fall
    inside it in a confirmed CRS (like a footprint candidate)."""
    lead = leading_key(raster_name)
    sl = skeleton(lead)
    for p in projects:
        sk = skeleton(p["key"])
        if len(sk) >= 4 and sl and (sl == sk or (len(sk) >= 5 and sk in sl)):
            return p["key"]
    return None


def _similarity(raster_name: str, projects: list[dict[str, str]]) -> int:
    """Shared word count between a raster name and the project names (ranking of footprint candidates)."""
    ws = {w for w in words(raster_name) if w not in _GENERIC and len(w) >= 3}
    pw = {w for p in projects for w in words(p["name"]) if w not in _GENERIC and len(w) >= 3}
    return len(ws & pw)


def name_claims(name: str) -> dict[str, Any]:
    """Properties a raster NAME states (to be verified against the raster's metadata)."""
    out: dict[str, Any] = {}
    m = _NAME_EPSG.search(name or "")
    if m:
        out["epsg"] = int(m.group(1))
    m = _NAME_RES.search(name or "")
    if m:
        try:
            out["res_m"] = float(m.group(1).lower().replace("p", "."))
        except ValueError:
            pass
    for label, rx in _NAME_VERTICAL:
        if rx.search(name or ""):
            out["vertical"] = label
            break
    return out


@dataclass
class RepositoryScan:
    files: list[SourceFile] = field(default_factory=list)  # matched rasters (+ sidecars) and spatial candidates
    info: dict[str, dict[str, Any]] = field(default_factory=dict)  # raster file_id -> {match, group, repository}
    report: dict[str, Any] = field(default_factory=dict)


def scan_repositories(connector, projects: list[dict[str, str]], stop: Callable[[], bool] | None = None,
                      progress: Callable[[int, int], None] | None = None,
                      crs_epsg: int | None = None) -> RepositoryScan:
    """List the configured repositories (rasters + sidecars only) and keep the project's rasters.
    A repository that cannot be opened is reported with the reason - never treated as empty.
    v5.4.2: `crs_epsg` = the CONFIRMED collar CRS. Without a name match, footprint candidates whose name states
    that EPSG are checked first - an ordering hint only: a candidate is still used only when the collars fall
    inside it (the name never proves the CRS or the coverage)."""
    from ..connectors.base import SourceAccessError

    cfg = tcfg()
    max_spatial = int(cfg.get("repository_spatial_candidates", 4))
    scan = RepositoryScan()
    reps = []
    urls = repository_urls()
    for i, url in enumerate(urls):
        rep: dict[str, Any] = {"index": i + 1, "status": "", "rasters": 0, "matched": [], "not_matched": 0,
                               "spatial_candidates": [], "unlisted": 0}
        reps.append(rep)
        try:
            root = connector.resolve_more(url)
        except SourceAccessError as exc:
            rep.update(status="NOT_ACCESSIBLE", code=exc.code, message=exc.message)
            continue
        except Exception as exc:  # a malformed configured link
            rep.update(status="NOT_ACCESSIBLE", code=type(exc).__name__, message="the repository link is not valid")
            continue
        rep["name"] = root.name
        stats: dict[str, Any] = {}
        try:
            listed = connector.list_tree(root, lambda f: is_raster(f) or is_sidecar(f), None, stats,
                                         progress=progress, stop=stop)
        except SourceAccessError as exc:
            rep.update(status="NOT_ACCESSIBLE", code=exc.code, message=exc.message)
            continue
        rep["unlisted"] = len(stats.get("unlisted_paths") or [])
        rasters = [f for f in listed if is_raster(f)]
        rep["rasters"] = len(rasters)
        matched, others = [], []
        for f in rasters:
            k = name_match(f.name, projects)
            (matched if k else others).append((f, k))
        rep["status"] = "SEARCH_INCOMPLETE" if rep["unlisted"] else "SEARCHED"
        rep["not_matched"] = len(others)
        chosen = list(matched)
        similar: dict[str, str] = {}
        if not matched:  # no name match: similar names first, then elevation-named rasters by footprint
            from .classify import name_role
            for f, _ in others:
                k = similar_match(f.name, projects)
                if k:
                    similar[f.file_id] = k
            elev = [(f, None) for f, _ in others if f.file_id in similar or name_role(f)[0] in ("dem", "dsm")]
            # ranking: similar name, the confirmed collar EPSG stated in the name (v5.4.2), shared words, then
            # smaller files (header reads are small either way)
            elev.sort(key=lambda fk: (fk[0].file_id not in similar,
                                      bool(crs_epsg) and name_claims(fk[0].name).get("epsg") != crs_epsg,
                                      -_similarity(fk[0].name, projects), fk[0].size or 0))
            chosen = elev[:max_spatial]
            rep["spatial_candidates"] = [f.name for f, _ in chosen]
            rep["similar_names"] = [f.name for f, _ in chosen if f.file_id in similar]
            rep["footprint_candidates_not_checked"] = max(0, len(elev) - len(chosen))
        for f, k in chosen:
            match = "name" if k else "similar" if f.file_id in similar else "spatial"
            scan.info[f.file_id] = {"repository": i + 1, "match": match,
                                    "group": leading_key(f.name) or k or f.name, "project_key": k or similar.get(f.file_id)}
            if k:
                rep["matched"].append(f.name)
        keep = {f.file_id for f, _ in chosen}
        stems = {re.sub(r"\.[a-z0-9]+$", "", f.name.lower()) for f, _ in chosen}
        for f in listed:
            if f.file_id in keep or (is_sidecar(f) and any(f.name.lower().startswith(s) for s in stems)):
                scan.files.append(f)
    groups = sorted({v["group"] for v in scan.info.values() if v["match"] == "name"})
    scan.report = {"configured": len(urls), "repositories": reps, "projects": projects,
                   "match_groups": groups, "ambiguous": len(groups) > 1, "crs_epsg": crs_epsg}
    return scan
