"""Drilling data source selection (v4.5): which listed table files make the ACTUAL drilling model.

A drilling folder usually mixes measured field acquisition with planning, processing products,
historical compilations and files marked for deletion. Before any file is downloaded, each table
file gets a dataset class from its folder path and name (metadata only, configurable keywords in
`discovery.provenance`; nothing names a project):

    review          name / folder says delete, obsolete, superseded, backup...  -> flagged, never imported
    planned         Planning / planned / proposed / design ...                   -> not measured drilling
    historical      historical / legacy / previous ...                           -> separate dataset
    derived         Processing / QA-QC / interpretation / modelling folders       -> separate dataset
    actual          field acquisition                                            -> default model
    actual_earlier  actual field data of an earlier year than the latest one     -> separate dataset

Year folders ("2025", "2026 season") are found in the path; the default is the LATEST year that has
actual (non-planned, non-review) table files - never a configured year. Files with no year folder
stay `actual`. Other datasets are listed in the discovery report with their files and can be
selected for a run (`ProcessRequest.datasets`); every file keeps its provenance.

Equivalent exports - the same table saved as .xlsx / Google Sheet / .xls / .csv next to each other
(same folder, same name) - are read once: the workbook (all sheets) is preferred; the others are
listed as EQUIVALENT_EXPORT and can be read on request. Byte-identical copies are already removed
by the Drive listing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .. import config
from ..models import SourceFile
from ..terrain.classify import _has_keyword, _tokens

DATASETS = ("actual", "actual_earlier", "planned", "historical", "derived", "review")
DEFAULT_DATASETS = ("actual",)
_YEAR = re.compile(r"^\s*(?:\d{1,2}\s*[.)_\-]\s*)?((?:19|20)\d{2})(?:\s*(?:он|оны|year|season|campaign|field|"
                   r"field season|program|programme))?\s*$", re.I)
# workbook (all sheets) first; a Google Sheet needs an export request; a CSV holds one sheet only
_WORKBOOK_PREF = {".xlsx": 0, ".xlsm": 0, ".gsheet": 1, ".xls": 2, ".csv": 3, ".tsv": 3, ".txt": 4}


def pcfg() -> dict:
    return config.system()["discovery"].get("provenance", {})


def _kw(text: str, key: str) -> bool:
    return _has_keyword(_tokens(text), pcfg().get(key, []))


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


def year_of(path: str) -> int | None:
    """The year folder closest to the file (None: no year folder in the path)."""
    for seg in reversed([p for p in path.split("/") if p]):
        m = _YEAR.match(seg)
        if m:
            return int(m.group(1))
    return None


def classify_file(sf: SourceFile) -> tuple[str, str]:
    """(dataset class, reason) from the folder path and the file name."""
    segs = [p for p in sf.path.split("/") if p]
    stem = _stem(sf.name)
    if _kw(stem, "review_name_keywords") or any(_kw(s, "review_folder_keywords") for s in segs):
        return "review", "name or folder marks it for deletion / as superseded"
    for s in segs:
        if _kw(s, "planned_keywords"):
            return "planned", f"planning folder '{s}'"
    if _kw(stem, "planned_keywords"):
        return "planned", "planned / design file name"
    for s in segs:
        if _kw(s, "historical_keywords"):
            return "historical", f"historical folder '{s}'"
    if _kw(stem, "historical_keywords"):
        return "historical", "historical file name"
    for s in segs:
        if _kw(s, "derived_folder_keywords"):
            return "derived", f"processing / QA-QC folder '{s}'"
    return "actual", ""


def is_integrated(sf: SourceFile) -> bool:
    """An integrated / consolidated table by its name (one file for many holes)."""
    return _kw(_stem(sf.name), "integrated_keywords")


@dataclass
class Selection:
    selected: list[SourceFile] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)  # {file, dataset, reason, status}
    classes: dict[str, str] = field(default_factory=dict)  # file_id -> dataset
    reasons: dict[str, str] = field(default_factory=dict)
    years: list[int] = field(default_factory=list)
    latest_year: int | None = None
    datasets: tuple[str, ...] = DEFAULT_DATASETS
    equivalents: list[dict[str, Any]] = field(default_factory=list)
    integrated: dict[str, Any] | None = None  # integrated pXRF table check (engine._read_with_integrated)

    def report(self) -> dict[str, Any]:
        counts: dict[str, int] = {d: 0 for d in DATASETS}
        for c in self.classes.values():
            counts[c] = counts.get(c, 0) + 1
        by: dict[str, list[dict]] = {}
        for e in self.excluded:
            by.setdefault(e["dataset"], []).append({"name": e["file"].name, "path": e["file"].path,
                                                    "file_id": e["file"].file_id, "reason": e["reason"],
                                                    "status": e["status"]})
        return {"selected_datasets": list(self.datasets), "latest_year": self.latest_year, "years": self.years,
                "files_by_dataset": counts, "selected_files": len(self.selected),
                "excluded": {k: v[:300] for k, v in by.items()},
                "equivalent_exports": self.equivalents[:300], "integrated": self.integrated}


def select_sources(files: list[SourceFile], datasets: list[str] | tuple[str, ...] | None = None,
                   tabular: set[str] | None = None) -> Selection:
    """Split the listed files into the selected datasets and the rest (reported). Non-table files
    (rasters for the terrain stage...) are passed through unchanged."""
    cfg = config.system()["discovery"]
    tabular = tabular or (set(cfg.get("tabular_extensions", [])) | set(cfg.get("archive_extensions", []))
                          | {".gsheet"})
    want = tuple(d for d in (datasets or DEFAULT_DATASETS) if d in DATASETS) or DEFAULT_DATASETS
    sel = Selection(datasets=want)
    tables = [f for f in files if f.extension in tabular]
    others = [f for f in files if f.extension not in tabular]
    for f in tables:
        cls, why = classify_file(f)
        sel.classes[f.file_id], sel.reasons[f.file_id] = cls, why
    years = sorted({y for f in tables if sel.classes[f.file_id] == "actual" for y in [year_of(f.path)] if y})
    sel.years = years
    sel.latest_year = years[-1] if years else None
    if sel.latest_year is not None:
        for f in tables:
            y = year_of(f.path)
            if sel.classes[f.file_id] == "actual" and y is not None and y < sel.latest_year:
                sel.classes[f.file_id] = "actual_earlier"
                sel.reasons[f.file_id] = f"field year {y} (latest field year with data: {sel.latest_year})"
    chosen = []
    for f in tables:
        cls = sel.classes[f.file_id]
        if cls in want:
            chosen.append(f)
        else:
            sel.excluded.append({"file": f, "dataset": cls, "reason": sel.reasons[f.file_id],
                                 "status": "REVIEW_FLAGGED" if cls == "review" else "NOT_SELECTED_DATASET"})
    chosen = _drop_equivalents(chosen, sel, "equivalent_exports" in (datasets or ()))
    sel.selected = chosen + others
    return sel


def _drop_equivalents(files: list[SourceFile], sel: Selection, keep_all: bool) -> list[SourceFile]:
    groups: dict[tuple[str, str], list[SourceFile]] = {}
    for f in files:
        if f.container_id:  # archive members are handled with their archive
            groups.setdefault((f.file_id, ""), []).append(f)
            continue
        stem = f.name if f.is_google_sheet else _stem(f.name)  # a Google Sheet's name has no extension
        groups.setdefault((f.path.lower(), stem.strip().lower()), []).append(f)
    out = []
    for g in groups.values():
        if len(g) == 1 or len({f.extension for f in g}) == 1:
            out += g
            continue
        g = sorted(g, key=lambda f: (_WORKBOOK_PREF.get(f.extension, 4), -(f.size or 0)))
        out.append(g[0])
        for f in g[1:]:
            if keep_all:
                out.append(f)
                continue
            sel.equivalents.append({"name": f.name, "path": f.path, "file_id": f.file_id, "kept": g[0].name})
            sel.excluded.append({"file": f, "dataset": sel.classes.get(f.file_id, "actual"),
                                 "reason": f"equivalent export of {g[0].name} (read once)",
                                 "status": "EQUIVALENT_EXPORT"})
    return out
