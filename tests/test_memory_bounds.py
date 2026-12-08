"""Bounded, memory-safe table reading (SYNTHETIC data only, generated in memory).

Padded / inflated worksheet ranges, streaming CSV, per-sheet and per-run cell budgets, the memory
guard, lazy ZIP members and per-sheet isolation. A table beyond a limit is reported with the
exact limitation, never silently truncated.
"""

from __future__ import annotations

import io
import re
import time
import zipfile

import numpy as np
from openpyxl import Workbook
from openpyxl.styles import Font

import ngm3d.discovery as discovery_mod
import ngm3d.discovery.tables as tables_mod
from ngm3d.discovery import discover
from ngm3d.discovery.tables import TableLimits, expand_zip, iter_grids, read_grids
from ngm3d.models import SourceFile
from ngm3d.trajectory.engine import STRAIGHT, HoleTrajectory, trace_polylines
from tests.fixtures import synthetic as syn

COLLAR = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
          ["FXDH9001", 600100.0, 5100200.0, 1250.0, 90, -60, 120],
          ["FXDH9002", 600300.0, 5100150.0, 1248.5, 0, -90, 80]]


def sf(name: str, size: int | None = None, path: str = "Drilling") -> SourceFile:
    return SourceFile(f"id-{name}", name, path, "application/octet-stream", size=size)


def fetcher(files: dict[str, bytes], calls: list | None = None):
    def fetch(f: SourceFile) -> bytes:
        if calls is not None:
            calls.append(f.name)
        return files[f.name]
    return fetch


def inflate_dimension(data: bytes) -> bytes:
    """Rewrite every sheet's stored used range to the whole grid (A1:XFD1048576)."""
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            body = src.read(info)
            if info.filename.startswith("xl/worksheets/sheet"):
                body, n = re.subn(rb'<dimension ref="[^"]*"\s*/>', b'<dimension ref="A1:XFD1048576"/>', body)
                assert n == 1
            dst.writestr(info, body)
    return out.getvalue()


# ------------------------------------------------------------------ worksheets
def test_inflated_used_range_reads_only_stored_cells():
    data = inflate_dimension(syn.xlsx({"Collar": COLLAR}))
    t0 = time.perf_counter()
    [(sheet, rows, hints)] = list(iter_grids(sf("c.xlsx"), data))
    assert time.perf_counter() - t0 < 5  # padded to 1,048,576 x 16,384 this would never finish
    assert sheet == "Collar" and len(rows) == 3 and max(len(r) for r in rows) == 7
    assert rows[1][:2] == ["FXDH9001", 600100.0]


def test_styled_empty_cells_do_not_widen_rows():
    wb = Workbook()
    ws = wb.active
    ws.title = "Collar"
    for r in COLLAR:
        ws.append(r)
    for i in range(1, 200):  # formatting far to the right and far below the data
        ws.cell(row=i, column=600).font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    [(_, rows, _)] = list(iter_grids(sf("c.xlsx"), buf.getvalue()))
    assert max(len(r) for r in rows) == 7
    assert all(r == () for r in rows[3:])  # styled-only rows cost one shared empty row each
    res = discover([sf("c.xlsx")], lambda f: buf.getvalue())
    assert res.file_reports[0]["status"] == "PARSED" and res.tables[0].kind == "collar"
    assert len(res.tables[0].frame) == 2


def test_sheet_without_header_is_not_read_further():
    numbers = [[float(i), float(i) * 2] for i in range(5000)]
    data = syn.xlsx({"Numbers": numbers, "Collar": COLLAR})
    grids = list(iter_grids(sf("w.xlsx"), data, tables_mod.default_matcher()))
    assert grids[0][2].get("no_header") and len(grids[0][1]) == 40
    assert grids[1][0] == "Collar" and len(grids[1][1]) == 3
    res = discover([sf("w.xlsx")], lambda f: data)
    assert [t.sheet for t in res.tables] == ["Collar"]


def test_read_grids_keeps_every_sheet():
    data = syn.xlsx({"A": [["x"]], "B": COLLAR})
    assert [g[0] for g in read_grids(sf("w.xlsx"), data)] == ["A", "B"]


# ------------------------------------------------------------------ limits are reported, never truncated
def test_sheet_over_the_cell_limit_is_reported_whole_and_other_sheets_are_read():
    rng = np.random.RandomState(1)
    data = syn.xlsx({"Results": syn.vanta_rows("FXDH9001", range(1, 61), rng), "Collar": COLLAR})
    res = discover([sf("big.xlsx")], lambda f: data, limits=TableLimits(max_sheet_cells=500))
    rep = res.file_reports[0]
    assert rep["status"] == "PARSED_PARTLY"
    assert [t.sheet for t in res.tables] == ["Collar"]  # nothing of the large sheet is used
    [lim] = rep["limits"]
    assert lim["sheet"] == "Results" and lim["code"] == "SHEET_TOO_LARGE"
    assert "500 cells" in lim["message"] and "export the needed columns" in lim["message"]


def test_run_cell_budget_stops_later_tables_with_the_reason():
    files = {"a.xlsx": syn.xlsx({"Collar": COLLAR}), "b.csv": syn.csv_bytes(COLLAR), "c.csv": syn.csv_bytes(COLLAR)}
    res = discover([sf("a.xlsx"), sf("b.csv")], fetcher(files), limits=TableLimits(max_total_cells=25))
    a, b = res.file_reports
    assert a["status"] == "PARSED"  # 14 cells kept; 11 left - less than the next table
    assert b["status"] == "LIMIT_EXCEEDED" and b["limits"][0]["code"] == "SESSION_BUDGET"
    assert "already holds 14 table cells" in b["limits"][0]["message"]
    res = discover([sf("a.xlsx"), sf("c.csv")], fetcher(files), limits=TableLimits(max_total_cells=14,
                                                                                   max_sheet_cells=100))
    assert [r["status"] for r in res.file_reports] == ["LIMIT_EXCEEDED", "LIMIT_EXCEEDED"]


def test_table_file_over_the_size_limit_is_not_downloaded():
    calls: list = []
    res = discover([sf("huge.xlsx", size=150 * 1048576)], fetcher({}, calls), limits=TableLimits(max_file_mb=100))
    rep = res.file_reports[0]
    assert calls == [] and rep["status"] == "SKIPPED_TABLE_LIMIT"
    assert "150 MB" in rep["limit"] and "100 MB" in rep["limit"]
    res = discover([sf("photos.zip", size=300 * 1048576)], fetcher({}, calls))
    assert calls == [] and res.file_reports[0]["status"] == "SKIPPED_TOO_LARGE" and "250 MB" in res.file_reports[0]["limit"]


def test_memory_guard_skips_a_file_before_reading_it(monkeypatch):
    calls: list = []
    monkeypatch.setattr(discovery_mod, "memory_over", lambda limit: 455.0)
    res = discover([sf("c.xlsx")], fetcher({"c.xlsx": syn.xlsx({"Collar": COLLAR})}, calls),
                   limits=TableLimits(rss_soft_limit_mb=400))
    rep = res.file_reports[0]
    assert calls == [] and rep["status"] == "SKIPPED_MEMORY_BUDGET" and "455.0 MB" in rep["limit"]
    assert "limit 400 MB" in rep["limit"]
    assert res.tables == []


def test_memory_guard_during_a_large_sheet(monkeypatch):
    monkeypatch.setattr(tables_mod, "_RSS_CHECK_ROWS", 10)
    monkeypatch.setattr(tables_mod, "memory_over", lambda limit: 470.0)
    rng = np.random.RandomState(2)
    data = syn.xlsx({"Results": syn.vanta_rows("FXDH9001", range(1, 61), rng)})
    res = discover([sf("p.xlsx")], lambda f: data, limits=TableLimits(rss_soft_limit_mb=400))
    rep = res.file_reports[0]
    assert rep["status"] == "LIMIT_EXCEEDED" and rep["limits"][0]["code"] == "MEMORY_BUDGET"
    assert res.tables == []


def test_out_of_memory_in_one_file_does_not_stop_the_others(monkeypatch):
    real = tables_mod.locate_table

    def locate(sf_, sheet, rows, matcher=None, hints=None):
        if sf_.name == "a.xlsx":
            raise MemoryError
        return real(sf_, sheet, rows, matcher, hints)
    monkeypatch.setattr(discovery_mod, "locate_table", locate)
    files = {"a.xlsx": syn.xlsx({"Collar": COLLAR}), "b.xlsx": syn.xlsx({"Collar": COLLAR})}
    res = discover([sf("a.xlsx"), sf("b.xlsx")], fetcher(files))
    assert [r["status"] for r in res.file_reports] == ["SKIPPED_MEMORY_BUDGET", "PARSED"]


# ------------------------------------------------------------------ isolation
def test_a_malformed_sheet_does_not_stop_the_file(monkeypatch):
    real = tables_mod.locate_table

    def locate(sf_, sheet, rows, matcher=None, hints=None):
        if sheet == "Broken":
            raise ValueError("synthetic parse failure")
        return real(sf_, sheet, rows, matcher, hints)
    monkeypatch.setattr(discovery_mod, "locate_table", locate)
    data = syn.xlsx({"Broken": COLLAR, "Collar": COLLAR})
    res = discover([sf("w.xlsx")], lambda f: data)
    rep = res.file_reports[0]
    assert rep["status"] == "PARSED_PARTLY" and rep["sheet_errors"] == [{"sheet": "Broken", "error": "ValueError"}]
    assert [t.sheet for t in res.tables] == ["Collar"]


def test_corrupt_workbook_is_reported_not_raised():
    res = discover([sf("bad.xlsx")], lambda f: b"PK\x03\x04 not a workbook")
    assert res.file_reports[0]["status"].startswith("UNSUPPORTED: Cannot open workbook")


# ------------------------------------------------------------------ CSV streaming
def test_csv_encodings_are_detected_without_a_decoded_copy():
    rows = [["Цооног", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]] + COLLAR[1:]
    for enc in ("cp1251", "utf-8-sig", "utf-16"):
        data = syn.csv_bytes(rows, encoding=enc)
        [(_, got, hints)] = list(iter_grids(sf("c.csv"), data))
        assert got[0][0] == "Цооног" and got[1][0] == "FXDH9001", enc
        assert hints == {"decimal_comma": False}


def test_semicolon_csv_keeps_the_decimal_comma_hint():
    data = syn.csv_bytes([["Hole ID", "Easting", "Northing"], ["FXDH9001", "600100,5", "5100200,0"]], sep=";")
    [(_, rows, hints)] = list(iter_grids(sf("c.csv"), data))
    assert hints["decimal_comma"] and rows[1] == ["FXDH9001", "600100,5", "5100200,0"]


# ------------------------------------------------------------------ ZIP members
def test_zip_members_are_decompressed_one_at_a_time_and_only_if_tabular(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("photos/core_box.jpg", b"\xff\xd8" + b"0" * 200000)
        zf.writestr("collar.csv", syn.csv_bytes(COLLAR))
    members = expand_zip(sf("pack.zip"), buf.getvalue())
    assert [m.name for m, _ in members] == ["core_box.jpg", "collar.csv"]
    assert all(callable(load) for _, load in members) and members[0][0].size == 200002
    read: list = []
    real_call = tables_mod._ZipMember.__call__
    monkeypatch.setattr(tables_mod._ZipMember, "__call__", lambda self: read.append(self.info.filename)
                        or real_call(self))
    res = discover([sf("pack.zip")], lambda f: buf.getvalue())
    assert read == ["collar.csv"]  # the photo was never decompressed
    st = {r["path"].rsplit("/", 1)[-1]: r["status"] for r in res.file_reports}
    assert st == {"pack.zip": "ARCHIVE_EXPANDED (2 members)", "core_box.jpg": "SKIPPED_NON_TABULAR",
                  "collar.csv": "PARSED"}


# ------------------------------------------------------------------ hole traces (HTTP 500 regression)
def test_trace_without_eoh_and_without_reading_depths_is_skipped_not_a_crash():
    tr = HoleTrajectory("FXDH9001", STRAIGHT, "ABSOLUTE", 600100.0, 5100200.0, 1250.0, None, _az=90.0, _dip=60.0)
    ok = HoleTrajectory("FXDH9002", STRAIGHT, "ABSOLUTE", 600300.0, 5100150.0, 1248.5, 10.0, _az=0.0, _dip=90.0)
    traces = trace_polylines({"FXDH9001": tr, "FXDH9002": ok}, {"FXDH9001": float("nan")})
    assert set(traces["Hole_ID"]) == {"FXDH9002"}
    huge = HoleTrajectory("FXDH9003", STRAIGHT, "ABSOLUTE", 0.0, 0.0, 0.0, 1e9, _az=0.0, _dip=90.0)
    assert len(trace_polylines({"FXDH9003": huge}, {})) <= 5001  # implausible EOH: bounded points


def test_memory_guard_limit_comes_from_config_or_environment(monkeypatch):
    from ngm3d import memory

    monkeypatch.delenv("NGM_RSS_SOFT_LIMIT_MB", raising=False)
    for k in ("TARGET", "SOFT", "HARD"):
        monkeypatch.delenv(f"NGM_MEMORY_{k}_MB", raising=False)
    monkeypatch.setattr(memory, "_probe", lambda: {"used_mb": 100.0, "container_limit_mb": None})
    # v4.8: the container memory budget's soft limit (config memory.soft_mb), was a fixed 400 MB
    assert TableLimits.from_config().rss_soft_limit_mb == 380
    monkeypatch.setenv("NGM_RSS_SOFT_LIMIT_MB", "450")
    assert TableLimits.from_config().rss_soft_limit_mb == 450
    monkeypatch.setenv("NGM_RSS_SOFT_LIMIT_MB", "0")
    assert TableLimits.from_config().rss_soft_limit_mb is None
