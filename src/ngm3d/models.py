"""Shared data structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

import pandas as pd

GOOGLE_FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
GOOGLE_SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@dataclass(frozen=True)
class SourceRoot:
    """The resolved top-level source (a Drive folder or a single file)."""

    source_type: str
    id: str
    name: str
    kind: str  # folder | file
    url: str
    shared_drive_id: str | None = None


@dataclass(frozen=True)
class SourceFile:
    """One file in the source tree. Content is fetched separately, in memory."""

    file_id: str
    name: str
    path: str  # folder path relative to the source root ("" for root)
    mime_type: str
    size: int | None = None
    modified_time: str | None = None
    checksum: str | None = None
    checksum_type: str | None = None  # md5 | sha256 | drive-version
    version: str | None = None
    container_id: str | None = None  # parent ZIP file id for ZIP members

    @property
    def full_path(self) -> str:
        return f"{self.path}/{self.name}" if self.path else self.name

    @property
    def extension(self) -> str:
        if self.mime_type == GOOGLE_SHEET_MIME:
            return ".gsheet"
        return PurePosixPath(self.name.lower()).suffix

    @property
    def is_google_sheet(self) -> bool:
        return self.mime_type == GOOGLE_SHEET_MIME

    def manifest_entry(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "name": self.name,
            "path": self.path,
            "mime_type": self.mime_type,
            "size": self.size,
            "modified_time": self.modified_time,
            "checksum": self.checksum,
            "checksum_type": self.checksum_type,
            "version": self.version,
            "container_id": self.container_id,
        }


@dataclass
class ElementColumn:
    column: str  # source column label
    analyte: str  # element symbol (Fe) or oxide formula (Fe2O3)
    analyte_type: str  # ELEMENT | OXIDE
    role: str  # value | error | lod
    unit_hint: str | None = None  # unit key (ppm | percent | ppb) from header
    sigma: str | None = None  # 1s | 2s | 3s from header


@dataclass
class RawTable:
    """One detected table (a sheet or CSV) with its header located."""

    source: SourceFile
    sheet: str | None
    header_row: int
    frame: pd.DataFrame  # data rows; columns are the (de-duplicated) source headers
    first_data_row: int  # 0-based index in the sheet of frame row 0
    units_row: dict[str, str] = field(default_factory=dict)
    preamble: list[str] = field(default_factory=list)
    column_map: dict[str, str] = field(default_factory=dict)  # source col -> standard col
    column_strength: dict[str, str] = field(default_factory=dict)  # source col -> strong|weak
    element_columns: list[ElementColumn] = field(default_factory=list)
    kind: str = "unknown"
    kind_scores: dict[str, float] = field(default_factory=dict)
    instrument_profile: str | None = None
    notes: list[str] = field(default_factory=list)
    n_rows: int | None = None  # data rows when `frame` was reduced to its header (terrain retry context)

    @property
    def label(self) -> str:
        return f"{self.source.full_path}" + (f" [{self.sheet}]" if self.sheet else "")

    def std_col(self, standard: str) -> str | None:
        for src, std in self.column_map.items():
            if std == standard:
                return src
        return None

    def value_elements(self) -> list[ElementColumn]:
        return [e for e in self.element_columns if e.role == "value"]

    def apply_column_map(self, extra: dict[str, str]) -> None:
        """Apply user-confirmed column roles {source column: standard column}.

        A confirmed column replaces any automatic match for the same standard column and is
        no longer treated as an element column."""
        extra = {c: s for c, s in (extra or {}).items() if c in self.frame.columns and s}
        if not extra:
            return
        targets = set(extra.values())
        cmap = {c: s for c, s in self.column_map.items() if s not in targets and c not in extra}
        cmap.update(extra)
        self.column_map = cmap
        self.column_strength.update({c: "confirmed" for c in extra})
        self.element_columns = [e for e in self.element_columns if e.column not in extra]
        if "columns_confirmed" not in self.notes:
            self.notes.append("columns_confirmed")


@dataclass
class Issue:
    """A validation finding reported in the QA/QC and validation reports."""

    severity: str  # INFO | WARNING | ERROR
    code: str
    message: str
    hole_id: str | None = None
    source: str | None = None
    count: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}
