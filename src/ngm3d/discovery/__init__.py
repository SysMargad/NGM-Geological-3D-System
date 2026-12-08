"""Dataset discovery: walk the source tree, read tabular files in memory, find tables."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from .. import config
from ..memory import budget as memory_budget, table_need_mb
from ..models import RawTable, SourceFile
from .classify import classify_table
from .schema import SchemaMatcher, default_matcher
from ..util import release_memory
from ..normalization.crs import crs_lines
from .tables import TableLimits, UnsupportedFile, expand_zip, iter_grids, locate_table, memory_over, timed

log = logging.getLogger(__name__)


@dataclass
class DiscoveryResult:
    tables: list[RawTable] = field(default_factory=list)
    file_reports: list[dict] = field(default_factory=list)
    content_sha256: dict[str, str] = field(default_factory=dict)
    # files Google Drive did not let us read (exact error per file); the run continues without them
    access_issues: list[dict] = field(default_factory=list)
    not_read: int = 0  # files not read because the stage time budget was reached (reported)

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


def _limit_text(hints: dict, sheet: str | None) -> str:
    where = f"sheet '{sheet}'" if sheet else "the file"
    if hints.get("limit") == "SHEET_TOO_LARGE":
        return (f"{where} has more than {hints['max_cells']:,} cells (stopped after {hints['rows_read']:,} rows) - "
                "more than this server can hold in memory for one table. Nothing of it was used: export the "
                "needed columns or split it into smaller files.")
    if hints.get("limit") == "MEMORY_BUDGET":
        return (f"{where} was not read: the server's memory reached {hints['rss_mb']} MB (limit "
                f"{hints['rss_limit_mb']} MB) after {hints['rows_read']:,} rows. Nothing of it was used: "
                "process fewer files at a time (hole filter) or split the file.")
    if hints.get("limit") == "SESSION_BUDGET":
        return (f"{where} was not read: this run already holds {hints['cells']:,} table cells (limit "
                f"{hints['max_total_cells']:,}). Use the hole filter or a narrower folder link.")
    return str(hints.get("limit"))


def discover(files: list[SourceFile], fetch: Callable[[SourceFile], bytes],
             matcher: SchemaMatcher | None = None,
             exclude: Callable[[SourceFile], bool] | None = None,
             column_map: Callable[[SourceFile], dict[str, str]] | None = None,
             kind_for: Callable[[SourceFile, str | None], str | None] | None = None,
             on_file: Callable[[int, int, SourceFile], None] | None = None,
             limits: TableLimits | None = None, stop: Callable[[], bool] | None = None,
             timer: dict[str, float] | None = None) -> DiscoveryResult:
    """Read every tabular file in memory and locate its tables - one file and one sheet at a time.

    column_map / kind_for apply user-confirmed column roles and table kinds (schema mapping);
    on_file(i, n, file) reports progress. File bytes are released after parsing. A file or sheet
    beyond the limits (TableLimits) is reported with the exact limitation, never truncated; a
    sheet that cannot be parsed is reported and the other sheets and files are still read.
    `stop()` true (stage time budget): the files not read yet are reported as
    NOT_READ_TIME_BUDGET (listed, never silently dropped) and the tables read so far are used; it is
    also checked inside a large sheet (the file being read is then dropped whole and reported).
    `timer` receives seconds per step: download, open_workbook, sheet_rows, header_detection,
    classification."""
    from ..parsers.pxrf_adapters import select_adapter

    matcher = matcher or default_matcher()
    cfg = config.system()["discovery"]
    lim = limits or TableLimits.from_config()
    tabular = set(cfg.get("tabular_extensions", [])) | {".gsheet"}
    archives = set(cfg.get("archive_extensions", []))
    max_bytes = int(config.system().get("google_drive", {}).get("max_file_mb", 250)) * 1024 * 1024
    max_table_bytes = lim.max_file_mb * 1024 * 1024
    result = DiscoveryResult()
    cells_kept = 0

    # an entry is (file, None) - fetched from the source - or (archive member, loader)
    queue: list[tuple[SourceFile, Callable[[], bytes] | bytes | None]] = [(f, None) for f in files]
    done = 0

    def not_read(sf: SourceFile, report: dict | None = None) -> None:
        r = report if report is not None else {"file_id": sf.file_id, "path": sf.full_path,
                                               "mime_type": sf.mime_type}
        r.update(status="NOT_READ_TIME_BUDGET", tables=[],
                 limit="Not read: the stage time budget was reached ('Continue processing' reads it without "
                       "repeating the files already read).")
        if report is None:
            result.file_reports.append(r)
        result.not_read += 1
    while queue:
        if stop is not None and stop():
            for sf, _ in queue:
                not_read(sf)
            queue.clear()
            break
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
        if not isinstance(data, bytes) and sf.size and sf.size > max_bytes:  # e.g. a zipped photo archive
            report["status"] = "SKIPPED_TOO_LARGE"
            report["limit"] = (f"The file is {sf.size / 1048576:.0f} MB; this server downloads files up to "
                               f"{max_bytes / 1048576:.0f} MB.")
            continue
        if ext in tabular and not isinstance(data, bytes) and sf.size and sf.size > max_table_bytes:
            report["status"] = "SKIPPED_TABLE_LIMIT"
            report["limit"] = (f"The file is {sf.size / 1048576:.0f} MB; this server reads tables up to "
                               f"{lim.max_file_mb:.0f} MB. Nothing of it was used: export the needed sheet / "
                               "columns or split the file.")
            continue
        if ext in tabular and cells_kept >= lim.max_total_cells:
            report["status"] = "SKIPPED_SESSION_BUDGET"
            report["limit"] = _limit_text({"limit": "SESSION_BUDGET", "cells": cells_kept,
                                           "max_total_cells": lim.max_total_cells}, None)
            continue
        # v4.8: a file is read only when its estimated parsing memory fits under the hard limit and the
        # container is below the soft limit - never merely because current use is below the limit
        need = table_need_mb(sf.size, ext)
        rss = memory_over(lim.rss_soft_limit_mb)
        if rss is None and lim.rss_soft_limit_mb:
            rss = memory_over(max(lim.rss_soft_limit_mb, memory_budget().hard_mb), need)
        if rss is not None:
            report["status"] = "SKIPPED_MEMORY_BUDGET"
            report["limit"] = (f"Not read yet: the server's memory is at {rss} MB (soft limit "
                               f"{lim.rss_soft_limit_mb:.0f} MB; this file needs about {need:.0f} MB more). Use "
                               "Continue processing to read it - files already read are not read again.")
            log.warning("table file skipped: memory budget (used_mb=%s need_mb=%.0f)", rss, need)  # no names
            continue
        try:
            with timed(timer, "download"):
                if data is None:
                    data = fetch(sf)
                elif callable(data):
                    data = data()
            result.content_sha256[sf.file_id] = hashlib.sha256(data).hexdigest()
            if ext in archives:
                members = expand_zip(sf, data)
                queue.extend(members)
                report["status"] = f"ARCHIVE_EXPANDED ({len(members)} members)"
                continue
            found, limited, failed = _read_tables(sf, data, matcher, lim, lim.max_total_cells - cells_kept, report,
                                                  result, column_map, kind_for, select_adapter, stop, timer)
        except _StopFile:  # the stage budget ended inside this file: nothing of it is used
            data = None
            not_read(sf, report)
            for qsf, _ in queue:
                not_read(qsf)
            queue.clear()
            break
        except UnsupportedFile as exc:
            report["status"] = f"UNSUPPORTED: {exc}"
            continue
        except MemoryError:
            data = None
            release_memory()
            report["status"] = "SKIPPED_MEMORY_BUDGET"
            report["limit"] = ("The server ran out of memory reading this file. Nothing of it was used: export the "
                               "needed sheet / columns or split the file.")
            log.warning("table file skipped: out of memory")
            continue
        except Exception as exc:  # keep going: one bad file must not stop the import
            if exc.__class__.__name__ == "SourceAccessError":
                _access_issue(result, report, sf, exc)  # re-raises errors that affect every request
                continue
            if exc.__class__.__name__ in ("ProcessingError", "ReadLimit"):  # cancellation / time limit
                raise
            report["status"] = f"ERROR: {type(exc).__name__}"
            log.warning("Could not read a source file (%s)", type(exc).__name__)  # no names in logs
            continue
        finally:
            data = None
        cells_kept += sum(t["rows"] * len(t["columns_all"]) for t in report["tables"])
        for t in report["tables"]:
            t.pop("columns_all", None)
        report["status"] = ("PARSED" if found and not (limited or failed) else
                            "PARSED_PARTLY" if found else
                            "LIMIT_EXCEEDED" if limited else
                            f"ERROR: {report['sheet_errors'][0]['error']}" if failed else "NO_TABLE_FOUND")
        if sf.size and sf.size > 5 * 1048576:
            release_memory()  # large file: hand its memory back before the next one
    return result


class _StopFile(Exception):
    """The stage time budget ended while a file was being read."""


def _read_tables(sf, data, matcher, lim, cells_left, report, result, column_map, kind_for,
                 select_adapter, stop=None, timer=None) -> tuple[int, int, int]:
    """Locate, map and classify the tables of one file, one sheet at a time. Returns (tables
    found, sheets over a limit, sheets that failed). The file's tables are added to `result` only
    when the whole file was read (a time-budget stop inside it raises _StopFile)."""
    found = limited = failed = 0
    max_cells = max(0, min(lim.max_sheet_cells, cells_left))
    tables_of_file: list[RawTable] = []
    for sheet, rows, hints in iter_grids(sf, data, matcher, max_cells, lim.rss_soft_limit_mb, stop, timer):
        if hints.get("limit") == "TIME_BUDGET":
            report["tables"] = []
            raise _StopFile()
        if hints.get("crs_text"):  # v4.6: a notes / metadata sheet stating the coordinate system
            report.setdefault("crs_text", []).extend(hints["crs_text"][:8])
        if rows is None and (hints.get("skipped") or hints.get("not_relevant")):
            report.setdefault("skipped_sheets", []).append(
                {"sheet": sheet, "reason": "sheet name (chart / pivot / lookup / instructions)"
                 if hints.get("skipped") else "no drillhole columns (hole, sample, depth, coordinates, elements)"})
            continue
        if rows is None:
            limited += 1
            if max_cells < lim.max_sheet_cells and hints.get("limit") == "SHEET_TOO_LARGE":
                hints = {"limit": "SESSION_BUDGET", "cells": lim.max_total_cells - cells_left,
                         "max_total_cells": lim.max_total_cells}
            report.setdefault("limits", []).append({"sheet": sheet, "code": hints.get("limit"),
                                                    "message": _limit_text(hints, sheet)})
            log.warning("table sheet not read: %s", hints.get("limit"))  # code only - no names
            continue
        try:
            with timed(timer, "header_detection"):
                table = locate_table(sf, sheet, rows, matcher, hints)
                if table is None and rows:
                    report.setdefault("crs_text", []).extend(crs_lines(rows)[:8])
        except MemoryError:
            raise
        except Exception as exc:  # one malformed sheet must not stop the file or the import
            failed += 1
            report.setdefault("sheet_errors", []).append({"sheet": sheet, "error": type(exc).__name__})
            log.warning("Could not read a source sheet (%s)", type(exc).__name__)
            continue
        finally:
            rows = None
        if table is None:
            continue
        try:
            with timed(timer, "classification"):
                if column_map:
                    table.apply_column_map(column_map(sf))
                if len(table.value_elements()) >= 2:
                    select_adapter(table)
                classify_table(table)
        except Exception as exc:
            failed += 1
            report.setdefault("sheet_errors", []).append({"sheet": sheet, "error": type(exc).__name__})
            log.warning("Could not classify a source table (%s)", type(exc).__name__)
            continue
        forced = kind_for(sf, sheet) if kind_for else None
        if forced:
            table.kind = "ignored" if forced == "ignore" else forced
            table.notes.append(f"kind_confirmed:{forced}")
        headers = [c for c in table.frame.columns if c != "__row__"]
        report["tables"].append({
            "sheet": sheet, "kind": table.kind, "rows": int(len(table.frame)),
            "header_row": table.header_row + 1, "instrument_profile": table.instrument_profile,
            "kind_confirmed": bool(forced),
            "columns": headers[:MAX_REPORTED_COLUMNS], "columns_all": headers,
            "mapped": {c: s for c, s in table.column_map.items() if c in headers[:MAX_REPORTED_COLUMNS]},
            "elements": sorted({e.analyte for e in table.value_elements()}),
            **({"not_pxrf": [n.split(":", 1)[1] for n in table.notes if n.startswith("not_pxrf:")][0]}
               if any(n.startswith("not_pxrf:") for n in table.notes) else {}),
        })
        tables_of_file.append(table)
        found += 1
        cells_left -= int(len(table.frame)) * len(headers)
    result.tables.extend(tables_of_file)
    return found, limited, failed


def file_matches(sf: SourceFile, pattern: str) -> bool:
    """Glob-like match against the full path (case-insensitive)."""
    rx = "^" + re.escape(pattern.lower()).replace(r"\*", ".*").replace(r"\?", ".") + "$"
    return re.match(rx, sf.full_path.lower()) is not None or re.match(rx, sf.name.lower()) is not None
