"""In-memory connector used by automated tests (synthetic fixtures only).

It keeps file bytes in RAM and never writes to disk.
"""

from __future__ import annotations

import hashlib
from pathlib import PurePosixPath

from ..models import GOOGLE_SHEET_MIME, XLSX_MIME, SourceFile, SourceRoot
from .base import SourceAccessError, SourceConnector
from .urls import parse_drive_url

_MIME_BY_EXT = {
    ".xlsx": XLSX_MIME,
    ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".zip": "application/zip",
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


class InMemoryConnector(SourceConnector):
    """files: {"folder/sub/name.ext": bytes}. A name ending in ".gsheet" is presented
    as a native Google Sheet (content must be XLSX bytes, as the Drive export gives)."""

    source_type = "memory_fixture"

    def __init__(self, folder_id: str, folder_name: str, files: dict[str, bytes],
                 accessible: bool = True, modified_time: str = "2026-01-01T00:00:00Z",
                 parents: list[str] | None = None):
        self.folder_id = folder_id
        self.folder_name = folder_name
        self.parents = list(parents or [])  # names of the folders above (nearest first)
        self.files = dict(files)
        self.accessible = accessible
        self.modified_time = modified_time
        self.fetch_count = 0
        self.range_bytes = 0  # bytes served by fetch_range (tests check that rasters are read in parts)
        self.list_calls = 0  # recursive listings served (tests check targeted discovery)
        self.counters = {"requests": 0, "downloads": 0, "bytes": 0}

    def resolve(self, url: str) -> SourceRoot:
        ref = parse_drive_url(url)
        if ref.id != self.folder_id:
            raise SourceAccessError("NOT_FOUND", f"Folder {ref.id} not found or not shared")
        if not self.accessible:
            raise SourceAccessError("ACCESS_DENIED", "Access denied to the source folder")
        return SourceRoot(self.source_type, self.folder_id, self.folder_name, "folder", url)

    def metrics(self) -> dict:
        return dict(self.counters)

    def folder_ancestors(self, root: SourceRoot, levels: int = 3) -> list[str]:
        return self.parents[:levels]

    def list_files(self, root: SourceRoot) -> list[SourceFile]:
        self.list_calls += 1
        out = []
        for full, data in sorted(self.files.items()):
            p = PurePosixPath(full)
            name, folder = p.name, str(p.parent) if str(p.parent) != "." else ""
            if name.endswith(".gsheet"):
                name, mime = name[: -len(".gsheet")], GOOGLE_SHEET_MIME
                checksum, ctype = "rev-" + hashlib.sha256(data).hexdigest()[:16], "drive-version"
            else:
                mime = _MIME_BY_EXT.get(p.suffix.lower(), "application/octet-stream")
                checksum, ctype = hashlib.md5(data).hexdigest(), "md5"
            fid = "mem-" + hashlib.sha1(full.encode()).hexdigest()[:20]
            out.append(SourceFile(fid, name, folder, mime, len(data), self.modified_time, checksum, ctype))
        return out

    def fetch(self, source_file: SourceFile) -> bytes:
        self.fetch_count += 1
        key = source_file.full_path
        if source_file.mime_type == GOOGLE_SHEET_MIME:
            key += ".gsheet"
        data = self.files[key]
        self.counters["requests"] += 1
        self.counters["downloads"] += 1
        self.counters["bytes"] += len(data)
        return data

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        data = self.files[source_file.full_path][start:end + 1]
        self.range_bytes += len(data)
        self.counters["requests"] += 1
        self.counters["bytes"] += len(data)
        return data
