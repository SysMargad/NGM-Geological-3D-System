"""Dataset discovery: walk the source tree, read tabular files in memory, find tables."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from .. import config
from ..models import RawTable, SourceFile
from .classify import classify_table
from .schema import SchemaMatcher, default_matcher
from .tables import UnsupportedFile, expand_zip, locate_table, read_grids

log = logging.getLogger(__name__)


@dataclass
class DiscoveryResult:
    tables: list[RawTable] = field(default_factory=list)
    file_reports: list[dict] = field(default_factory=list)
    content_sha256: dict[str, str] = field(default_factory=dict)
    # files Google Drive did not let us read (exact error per file); the run continues without them
    access_issues: list[dict] = field(default_factory=list)

    def by_kind(self, kind: str) -> list[RawTable]:
        return [t for t in self.tables if t.kind == kind]

    def kinds_summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for t in self.tables:
            out[t.kind] = out.get(t.kind, 0) + 1
        return out


def _is_dem(sf: SourceFile) -> bool:
    cfg = config.system()["discovery"]
    name = sf.name.lower()
    return sf.extension in cfg.get("dem_extensions", []) and any(k in name for k in cfg.get("dem_keywords", []))


MAX_REPORTED_COLUMNS = 80


def _access_issue(result: DiscoveryResult, report: dict, sf: SourceFile, exc) -> None:
    """A file Google Drive did not let us download: recorded with the actual error, skipped.
    Expired sign-in, missing scope, disabled API... stop the run (every request would fail)."""
    from ..connectors.drive_errors import FATAL_CODES, RESOLUTION, drive_link

    if exc.code in FATAL_CODES:
        raise exc
    detail = dict(getattr(exc, "detail", None) or {})
    detail.setdefault("operation", "download")
    detail.setdefault("code", exc.code)
    detail.setdefault("category", "download" if exc.code == "FILE_TOO_LARGE" else "other")
    detail.setdefault("resolution", RESOLUTION.get(exc.code, ""))
    detail.update(kind="file", id=sf.container_id or sf.file_id, name=sf.name, path=sf.full_path,
                  link=drive_link(sf.container_id or sf.file_id, False), final_status="SKIPPED",
                  message=exc.message)
    report["status"] = f"ACCESS_ERROR: {exc.code}"
    report["access"] = {k: detail.get(k) for k in ("http_status", "reason", "code", "operation", "retries")}
    result.access_issues.append(detail)
    log.warning("A source file could not be read (%s)", exc.code)  # no names in logs


def discover(files: list[SourceFile], fetch: Callable[[SourceFile], bytes],
             matcher: SchemaMatcher | None = None,
             exclude: Callable[[SourceFile], bool] | None = None,
             column_map: Callable[[SourceFile], dict[str, str]] | None = None,
             kind_for: Callable[[SourceFile, str | None], str | None] | None = None,
             on_file: Callable[[int, int, SourceFile], None] | None = None) -> DiscoveryResult:
    """Read every tabular file in memory and locate its tables.

    column_map / kind_for apply user-confirmed column roles and table kinds (schema mapping);
    on_file(i, n, file) reports progress. File bytes are released after parsing."""
    from ..parsers.pxrf_adapters import select_adapter

    matcher = matcher or default_matcher()
    cfg = config.system()["discovery"]
    tabular = set(cfg.get("tabular_extensions", [])) | {".gsheet"}
    archives = set(cfg.get("archive_extensions", []))
    max_bytes = int(config.system().get("google_drive", {}).get("max_file_mb", 250)) * 1024 * 1024
    result = DiscoveryResult()

    queue: list[tuple[SourceFile, bytes | None]] = [(f, None) for f in files]
    done = 0
    while queue:
        sf, data = queue.pop(0)
        done += 1
        if on_file:
            on_file(done, done + len(queue), sf)
        report = {"file_id": sf.file_id, "path": sf.full_path, "mime_type": sf.mime_type,
                  "status": "", "tables": []}
        result.file_reports.append(report)
        if exclude and exclude(sf):
            report["status"] = "EXCLUDED_BY_OVERRIDE"
            continue
        ext = sf.extension
        if _is_dem(sf):
            report["status"] = "DEM_METADATA_ONLY"
            continue
        if ext not in tabular and ext not in archives:
            report["status"] = "SKIPPED_NON_TABULAR"
            continue
        if data is None and sf.size and sf.size > max_bytes:  # e.g. a zipped photo archive in a master project
            report["status"] = "SKIPPED_TOO_LARGE"
            continue
        try:
            if data is None:
                data = fetch(sf)
            result.content_sha256[sf.file_id] = hashlib.sha256(data).hexdigest()
            if ext in archives:
                members = expand_zip(sf, data)
                queue.extend(members)
                report["status"] = f"ARCHIVE_EXPANDED ({len(members)} members)"
                continue
            grids = read_grids(sf, data)
        except UnsupportedFile as exc:
            report["status"] = f"UNSUPPORTED: {exc}"
            continue
        except Exception as exc:  # keep going: one bad file must not stop the import
            if exc.__class__.__name__ == "SourceAccessError":
                _access_issue(result, report, sf, exc)  # re-raises errors that affect every request
                continue
            report["status"] = f"ERROR: {type(exc).__name__}"
            log.warning("Could not read a source file (%s)", type(exc).__name__)  # no names in logs
            continue
        found = 0
        for sheet, rows, hints in grids:
            table = locate_table(sf, sheet, rows, matcher, hints)
            if table is None:
                continue
            if column_map:
                table.apply_column_map(column_map(sf))
            if len(table.value_elements()) >= 2:
                select_adapter(table)
            classify_table(table)
            forced = kind_for(sf, sheet) if kind_for else None
            if forced:
                table.kind = "ignored" if forced == "ignore" else forced
                table.notes.append(f"kind_confirmed:{forced}")
            headers = [c for c in table.frame.columns if c != "__row__"]
            report["tables"].append({
                "sheet": sheet, "kind": table.kind, "rows": int(len(table.frame)),
                "header_row": table.header_row + 1, "instrument_profile": table.instrument_profile,
                "kind_confirmed": bool(forced),
                "columns": headers[:MAX_REPORTED_COLUMNS],
                "mapped": {c: s for c, s in table.column_map.items() if c in headers[:MAX_REPORTED_COLUMNS]},
                "elements": sorted({e.analyte for e in table.value_elements()}),
            })
            result.tables.append(table)
            found += 1
        report["status"] = "PARSED" if found else "NO_TABLE_FOUND"
        del data
    return result


def file_matches(sf: SourceFile, pattern: str) -> bool:
    """Glob-like match against the full path (case-insensitive)."""
    rx = "^" + re.escape(pattern.lower()).replace(r"\*", ".*").replace(r"\?", ".") + "$"
    return re.match(rx, sf.full_path.lower()) is not None or re.match(rx, sf.name.lower()) is not None
