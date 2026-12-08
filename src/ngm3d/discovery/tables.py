"""Read tabular files from memory and locate header rows.

No file is written to disk: XLSX/XLS/CSV/ZIP content is parsed from bytes. Reading is bounded:
one sheet at a time, worksheet rows without padded empty cells, CSV decoded as a stream, ZIP
members decompressed one at a time, and sheets beyond the cell / memory budget reported with
the exact limitation instead of being truncated (TableLimits).
"""

from __future__ import annotations

import codecs
import csv
import io
import os
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Callable, Iterator

import pandas as pd

from .. import config
from ..models import RawTable, SourceFile
from ..parsers.values import parse_number, unit_key
from ..util import release_memory
from .schema import SchemaMatcher, default_matcher


class UnsupportedFile(Exception):
    pass


# --------------------------------------------------------------------- limits
@dataclass
class TableLimits:
    """What this server can hold while reading tables (config `discovery.limits`). A file or sheet
    beyond a limit is reported with the exact limitation - never silently truncated."""

    max_file_mb: float = 100.0  # downloaded table / workbook size
    max_sheet_cells: int = 3_000_000  # stored cells of one sheet / CSV
    max_total_cells: int = 8_000_000  # cells of all tables kept in one run
    rss_soft_limit_mb: float | None = 380.0  # stop reading before the instance runs out of memory (v4.8:
    # the container memory budget's soft limit, ngm3d/memory.py)

    @classmethod
    def from_config(cls) -> "TableLimits":
        c = (config.system().get("discovery", {}) or {}).get("limits", {}) or {}
        d = cls()
        rss = c.get("rss_soft_limit_mb")
        if rss is None:
            from ..memory import budget

            rss = budget().soft_mb
        env = os.environ.get("NGM_RSS_SOFT_LIMIT_MB", "").strip()  # host-specific tuning; "0" = off
        if env:
            try:
                rss = float(env)
            except ValueError:
                pass
        return cls(max_file_mb=float(c.get("max_file_mb", d.max_file_mb)),
                   max_sheet_cells=int(c.get("max_sheet_cells", d.max_sheet_cells)),
                   max_total_cells=int(c.get("max_total_cells", d.max_total_cells)),
                   rss_soft_limit_mb=float(rss) if rss else None)


def memory_over(limit_mb: float | None, need_mb: float = 0.0) -> float | None:
    """Memory in use in MB (v4.8: the container's, ngm3d/memory.py) if it - plus `need_mb` still to be
    allocated - is above the limit (after releasing freed memory), else None."""
    if not limit_mb:
        return None
    from ..memory import used_mb

    used = used_mb()
    if used is None or used + need_mb <= limit_mb:
        return None
    release_memory()
    used = used_mb()
    return used if used is not None and used + need_mb > limit_mb else None


# --------------------------------------------------------------------- grids
EMPTY_ROW: tuple = ()
_RSS_CHECK_ROWS = 5000


def _encoding(data: bytes) -> str:
    """The first configured encoding that decodes the whole file - checked in 1 MB chunks, so no
    decoded copy of a large CSV is held in memory."""
    encodings = config.system()["discovery"].get("csv_encodings", ["utf-8-sig", "cp1251", "latin-1"])
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    step = 1 << 20
    for enc in encodings:
        if enc == "utf-16":
            continue
        try:
            dec = codecs.getincrementaldecoder(enc)()
            for i in range(0, len(data), step):
                dec.decode(data[i:i + step])
            dec.decode(b"", final=True)
            return enc
        except (UnicodeDecodeError, LookupError):
            continue
    return "latin-1"


def _sniff_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:30])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in [",", ";", "\t", "|"]}
        return max(counts, key=counts.get) if any(counts.values()) else ","


def _trim(cells) -> list | tuple:
    """A worksheet row without its trailing empty cells: a padded or inflated used range (formatting
    to column XFD / row 1048576) costs no memory. Values are never changed."""
    n = len(cells)
    while n and cells[n - 1] is None:
        n -= 1
    return list(cells[:n]) if n else EMPTY_ROW


def _has_header(rows: list, matcher: SchemaMatcher) -> bool:
    return any(matcher.header_score(r) >= 2.0 for r in rows)  # the threshold locate_table uses


_DRILL_ROLES = {"Hole_ID", "Sample_ID", "Measurement_ID", "Easting", "Northing", "Depth_m", "From_m"}
_STOP_CHECK_ROWS = 2000


def header_relevant(rows: list, matcher: SchemaMatcher) -> bool:
    """Does the best header row of these first rows name drillhole columns (hole / sample / depth /
    coordinates) or at least two element columns? A sheet without them can never become a collar,
    survey, pXRF or interval table, so the rest of it is not read (v4.5: Stage B time)."""
    best, score = None, 0.0
    for r in rows:
        s = matcher.header_score(r)
        if s > score + 1e-9:
            best, score = r, s
    if best is None or score < 2.0:
        return False
    names = [str(c).strip() for c in best if not _is_blank(c)]
    cmap, _, elements = matcher.map_columns(names)
    return bool(set(cmap.values()) & _DRILL_ROLES) or sum(1 for e in elements if e.role == "value") >= 2


def skip_sheet_name(title: str | None) -> bool:
    """Chart / pivot / lookup / instruction sheets by name (config discovery.skip_sheet_keywords)."""
    if not title:
        return False
    from ..terrain.classify import _has_keyword, _tokens

    return _has_keyword(_tokens(title), config.system()["discovery"].get("skip_sheet_keywords", []))


class _Timer:
    """Adds elapsed seconds to timer[key] (no-op without a timer dict)."""

    def __init__(self, timer: dict | None, key: str):
        self.timer, self.key = timer, key

    def __enter__(self):
        import time

        self.t = time.perf_counter()
        return self

    def __exit__(self, *exc):
        if self.timer is not None:
            import time

            self.timer[self.key] = self.timer.get(self.key, 0.0) + time.perf_counter() - self.t
        return False


def timed(timer: dict | None, key: str) -> _Timer:
    return _Timer(timer, key)


def _collect(title: str | None, it: Iterator, hints: dict, matcher: SchemaMatcher | None, max_cells: int | None,
             rss_limit_mb: float | None, trim: bool, stop: Callable[[], bool] | None = None,
             timer: dict | None = None) -> tuple[str | None, list | None, dict]:
    """Rows of one sheet. A sheet with no table header in its first rows is not read further
    (`no_header`), nor one whose header names no drillhole columns (`not_relevant`); a sheet beyond
    the cell or memory budget is dropped whole with the limitation (`limit`) - a table is either
    read completely or not used. `stop()` true (stage time budget) ends the sheet with limit
    TIME_BUDGET: the caller drops the whole file (never a partly read table)."""
    with timed(timer, "sheet_rows"):
        return _collect_rows(title, it, hints, matcher, max_cells, rss_limit_mb, trim, stop)


def _collect_rows(title, it, hints, matcher, max_cells, rss_limit_mb, trim, stop):
    scan = int(config.system()["discovery"].get("header_scan_rows", 40))
    rows: list = []
    cells = 0
    for i, r in enumerate(it):
        row = _trim(r) if trim else (r if isinstance(r, list) else list(r))
        rows.append(row)
        cells += len(row)
        if matcher is not None and i + 1 == scan:
            if not _has_header(rows, matcher):
                return title, rows, {**hints, "no_header": True}
            if not header_relevant(rows, matcher):
                from ..normalization.crs import crs_lines  # a notes / metadata sheet may state the CRS
                return title, None, {**hints, "not_relevant": True, "crs_text": crs_lines(rows)}
        if stop is not None and i % _STOP_CHECK_ROWS == _STOP_CHECK_ROWS - 1 and stop():
            return title, None, {**hints, "limit": "TIME_BUDGET", "rows_read": i + 1}
        if max_cells is not None and cells > max_cells:
            return title, None, {**hints, "limit": "SHEET_TOO_LARGE", "rows_read": i + 1, "cells_read": cells,
                                 "max_cells": max_cells}
        if rss_limit_mb and i % _RSS_CHECK_ROWS == _RSS_CHECK_ROWS - 1:
            rss = memory_over(rss_limit_mb)
            if rss is not None:
                return title, None, {**hints, "limit": "MEMORY_BUDGET", "rows_read": i + 1, "rss_mb": rss,
                                     "rss_limit_mb": rss_limit_mb}
    return title, rows, hints


def iter_grids(sf: SourceFile, data: bytes, matcher: SchemaMatcher | None = None, max_cells: int | None = None,
               rss_limit_mb: float | None = None, stop: Callable[[], bool] | None = None,
               timer: dict | None = None) -> Iterator[tuple[str | None, list | None, dict]]:
    """Yield (sheet_name, rows, hints) one sheet at a time - only one sheet's rows are in memory.
    rows is None when the sheet exceeded a limit (hints['limit'] says which) or was skipped
    (hints['skipped']: a chart / pivot / lookup sheet by its name, or no drillhole columns)."""
    ext = sf.extension
    if ext in (".xlsx", ".xlsm", ".gsheet"):
        import openpyxl

        try:
            with timed(timer, "open_workbook"):
                wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # corrupt / not really xlsx
            raise UnsupportedFile(f"Cannot open workbook: {type(exc).__name__}") from None
        try:
            for ws in wb.worksheets:
                if matcher is not None and skip_sheet_name(ws.title):
                    yield ws.title, None, {"skipped": "sheet_name"}
                    continue
                if hasattr(ws, "reset_dimensions"):  # ignore a stored (possibly inflated) used range
                    ws.reset_dimensions()
                yield _collect(ws.title, ws.iter_rows(values_only=True), {}, matcher, max_cells, rss_limit_mb, True,
                               stop, timer)
        finally:
            wb.close()
        return
    if ext == ".xls":
        try:
            import xlrd
        except ImportError:
            raise UnsupportedFile("xlrd not installed for legacy .xls") from None
        try:
            with timed(timer, "open_workbook"):
                book = xlrd.open_workbook(file_contents=data, on_demand=True)
        except Exception as exc:
            raise UnsupportedFile(f"Cannot open workbook: {type(exc).__name__}") from None
        try:
            for idx in range(book.nsheets):
                sh = book.sheet_by_index(idx)
                if matcher is not None and skip_sheet_name(sh.name):
                    book.unload_sheet(idx)
                    yield sh.name, None, {"skipped": "sheet_name"}
                    continue
                out = _collect(sh.name, (sh.row_values(i) for i in range(sh.nrows)), {}, matcher, max_cells,
                               rss_limit_mb, False, stop, timer)
                book.unload_sheet(idx)
                yield out
        finally:
            book.release_resources()
        return
    if ext in (".csv", ".tsv", ".txt"):
        with timed(timer, "open_workbook"):
            enc = _encoding(data)
            delim = "\t" if ext == ".tsv" else _sniff_delimiter(data[:65536].decode(enc, errors="replace"))
        text = io.TextIOWrapper(io.BytesIO(data), encoding=enc, errors="replace", newline="")
        try:
            yield _collect(None, csv.reader(text, delimiter=delim), {"decimal_comma": delim == ";"}, matcher,
                           max_cells, rss_limit_mb, False, stop, timer)
        finally:
            text.detach()
        return
    raise UnsupportedFile(f"Unsupported file type {ext or sf.mime_type}")


def read_grids(sf: SourceFile, data: bytes) -> list[tuple[str | None, list[list[Any]], dict]]:
    """All sheets at once, without limits (small files and tests); discovery uses iter_grids."""
    return [g for g in iter_grids(sf, data)]


class _ZipMember:
    """Reads one archive member when discovery gets to it (members are not all held in memory)."""

    def __init__(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo):
        self.zf, self.info = zf, info

    def __call__(self) -> bytes:
        return self.zf.read(self.info)


def expand_zip(sf: SourceFile, data: bytes) -> list[tuple[SourceFile, Callable[[], bytes]]]:
    """Archive members as (SourceFile, loader): a member is decompressed only if discovery reads
    it (tables), one at a time; photos and other members are never decompressed."""
    cfg = config.system()["discovery"]
    max_total = float(cfg.get("zip_max_total_mb", 500)) * 1024 * 1024
    max_members = int(cfg.get("zip_max_members", 5000))
    out: list[tuple[SourceFile, Callable[[], bytes]]] = []
    total = 0
    zf = zipfile.ZipFile(io.BytesIO(data))
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > max_members:
        raise UnsupportedFile("ZIP has too many members")
    for info in infos:
        total += info.file_size
        if total > max_total:
            raise UnsupportedFile("ZIP expands beyond the configured size limit")
        member = PurePosixPath(info.filename)
        if member.name.startswith(".") or "__MACOSX" in member.parts:
            continue
        folder = "/".join(p for p in [sf.path, sf.name, str(member.parent)] if p and p != ".")
        out.append((SourceFile(
            file_id=f"{sf.file_id}!{info.filename}", name=member.name, path=folder,
            mime_type="application/octet-stream", size=info.file_size, modified_time=sf.modified_time,
            checksum=f"{info.CRC:08x}", checksum_type="crc32", container_id=sf.file_id), _ZipMember(zf, info)))
    return out


# --------------------------------------------------------------------- headers
def _is_blank(v) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and not v.strip())


def _header_names(cells: list[Any]) -> list[str]:
    names, seen = [], {}
    for i, c in enumerate(cells):
        name = str(c).strip() if not _is_blank(c) else f"_col{i}"
        if isinstance(c, float) and c.is_integer():
            name = str(int(c))
        if name in seen:
            seen[name] += 1
            name = f"{name}.{seen[name]}"
        else:
            seen[name] = 0
        names.append(name)
    return names


def locate_table(sf: SourceFile, sheet: str | None, rows: list[list[Any]],
                 matcher: SchemaMatcher | None = None, hints: dict | None = None) -> RawTable | None:
    matcher = matcher or default_matcher()
    scan = int(config.system()["discovery"].get("header_scan_rows", 40))
    best_idx, best_score = None, 0.0
    for i, row in enumerate(rows[:scan]):
        s = matcher.header_score(row)
        if s > best_score + 1e-9:
            best_idx, best_score = i, s
    if best_idx is None or best_score < 2.0:
        return None

    width = max((len(r) for r in rows), default=0)
    header_cells = list(rows[best_idx]) + [None] * (width - len(rows[best_idx]))
    names = _header_names(header_cells)
    column_map, strength, elements = matcher.map_columns(
        [n for n, c in zip(names, header_cells) if not _is_blank(c)])

    # Units row directly below the header (e.g. Bruker exports: "ppm" under each element).
    units_row: dict[str, str] = {}
    first_data = best_idx + 1
    if first_data < len(rows):
        nxt = list(rows[first_data]) + [None] * (width - len(rows[first_data]))
        value_cols = {e.column for e in elements if e.role == "value"}
        hits = {}
        numeric_in_elements = False
        for n, cell in zip(names, nxt):
            if n in value_cols:
                if parse_number(cell) is not None:
                    numeric_in_elements = True
                uk = unit_key(cell)
                if uk:
                    hits[n] = uk
        if value_cols and not numeric_in_elements and len(hits) >= max(1, len(value_cols) // 2):
            units_row = hits
            first_data += 1

    preamble = []
    for r in rows[:best_idx]:
        txt = " ".join(str(c).strip() for c in r if not _is_blank(c))
        if txt:
            preamble.append(txt[:300])

    body = [list(r) + [None] * (width - len(r)) for r in rows[first_data:]]
    frame = pd.DataFrame(body, columns=names, dtype=object) if body else pd.DataFrame(columns=names, dtype=object)
    del body
    if len(frame):
        nonblank = frame.map(lambda v: not _is_blank(v))
        frame = frame.loc[nonblank.any(axis=1)]
        keep = [c for c in frame.columns if not (c.startswith("_col") and not nonblank[c].loc[frame.index].any())]
        frame = frame[keep]
    frame = frame.copy()
    frame["__row__"] = [int(i) + first_data + 1 for i in frame.index]  # 1-based sheet row
    frame = frame.reset_index(drop=True)

    table = RawTable(source=sf, sheet=sheet, header_row=best_idx, frame=frame, first_data_row=first_data,
                     units_row=units_row, preamble=preamble, column_map=column_map,
                     column_strength=strength, element_columns=elements)
    if hints and hints.get("decimal_comma"):
        table.notes.append("decimal_comma")
    return table
