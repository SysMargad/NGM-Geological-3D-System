"""Read tabular files from memory and locate header rows.

No file is written to disk: XLSX/XLS/CSV/ZIP content is parsed from bytes.
"""

from __future__ import annotations

import csv
import hashlib
import io
import zipfile
from pathlib import PurePosixPath
from typing import Any

import pandas as pd

from .. import config
from ..models import RawTable, SourceFile
from ..parsers.values import parse_number, unit_key
from .schema import SchemaMatcher, default_matcher


class UnsupportedFile(Exception):
    pass


# --------------------------------------------------------------------- grids
def _decode(data: bytes) -> str:
    encodings = config.system()["discovery"].get("csv_encodings", ["utf-8-sig", "cp1251", "latin-1"])
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for enc in encodings:
        if enc == "utf-16":
            continue
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _sniff_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:30])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in [",", ";", "\t", "|"]}
        return max(counts, key=counts.get) if any(counts.values()) else ","


def read_grids(sf: SourceFile, data: bytes) -> list[tuple[str | None, list[list[Any]], dict]]:
    """Return [(sheet_name, rows, hints)]; rows are lists of raw cell values."""
    ext = sf.extension
    if ext in (".xlsx", ".xlsm", ".gsheet"):
        import openpyxl

        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # corrupt / not really xlsx
            raise UnsupportedFile(f"Cannot open workbook: {type(exc).__name__}") from None
        out = []
        try:
            for ws in wb.worksheets:
                rows = [list(r) for r in ws.iter_rows(values_only=True)]
                out.append((ws.title, rows, {}))
        finally:
            wb.close()
        return out
    if ext == ".xls":
        try:
            import xlrd
        except ImportError:
            raise UnsupportedFile("xlrd not installed for legacy .xls") from None
        book = xlrd.open_workbook(file_contents=data)
        return [(sh.name, [sh.row_values(i) for i in range(sh.nrows)], {}) for sh in book.sheets()]
    if ext in (".csv", ".tsv", ".txt"):
        text = _decode(data)
        delim = "\t" if ext == ".tsv" else _sniff_delimiter(text)
        rows = [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
        return [(None, rows, {"decimal_comma": delim == ";"})]
    raise UnsupportedFile(f"Unsupported file type {ext or sf.mime_type}")


def expand_zip(sf: SourceFile, data: bytes) -> list[tuple[SourceFile, bytes]]:
    cfg = config.system()["discovery"]
    max_total = float(cfg.get("zip_max_total_mb", 500)) * 1024 * 1024
    max_members = int(cfg.get("zip_max_members", 5000))
    out: list[tuple[SourceFile, bytes]] = []
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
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
            content = zf.read(info)
            folder = "/".join(p for p in [sf.path, sf.name, str(member.parent)] if p and p != ".")
            out.append((SourceFile(
                file_id=f"{sf.file_id}!{info.filename}", name=member.name, path=folder,
                mime_type="application/octet-stream", size=len(content), modified_time=sf.modified_time,
                checksum=hashlib.sha256(content).hexdigest(), checksum_type="sha256",
                container_id=sf.file_id), content))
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
