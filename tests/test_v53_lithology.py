"""v5.3 lithology of the geological logs: discovery of interval-log sheets, one log per hole (sheet and revision
choice), interval validation, colours, the payload block, the page module (static/lithology.js, Node) and the
engine end to end. Synthetic logs only (tests/fixtures/workload.py, fictitious hole IDs)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

from ngm3d import config
from ngm3d.connectors import InMemoryConnector
from ngm3d.discovery import discover
from ngm3d.engine import ProcessRequest, process
from ngm3d.normalization import normalize_intervals
from ngm3d.normalization.lithology import (lith_key, lithology_block, lithology_colors, lithology_status, revision,
                                           select_lithology)
from ngm3d.parsers.sample_id import SampleIdParser
from tests.fixtures import workload as wl

REPO = Path(__file__).resolve().parents[1]
STATIC = REPO / "src" / "ngm3d" / "dashboard" / "static"
NODE = shutil.which("node") or (shutil.which("node", path=r"C:\Program Files\nodejs") or None)
EOH = 210.0


def _discover(files: dict[str, bytes]):
    con = InMemoryConnector("1FixtureLogFolder000000000000", "Fixture logs", files)
    return discover(con.list_files("1FixtureLogFolder000000000000"), con.fetch)


def _geology(files: dict[str, bytes], holes: list[str]):
    res = _discover(files)
    return res, normalize_intervals(res.by_kind("geology"), SampleIdParser(set(holes)), "geology")


@pytest.fixture(scope="module")
def logs():
    hs = list(wl.holes(12))
    a, b = hs[0], hs[1]
    files = {f"Z/{a}/04. Geological Logging/{a}_Geological_Log.xlsx": wl.geology_log(a, EOH, 100, "A"),
             f"Z/{b}/04. Geological Logging/{b}_Geological_Log.xlsx": wl.geology_log(b, EOH, 101, "B")}
    res, geo = _geology(files, hs)
    return {"holes": (a, b), "res": res, "geo": geo}


# ------------------------------------------------------------------ discovery
def test_interval_log_sheets_of_both_layouts_are_geology_tables(logs):
    res = logs["res"]
    sheets = {(t.source.name, t.sheet): t for t in res.tables}
    for (_name, sheet), t in sheets.items():
        if sheet == "Interval log":
            mapped = set(t.column_map.values())
            assert t.kind == "geology", (sheet, t.kind_scores)
            assert {"From_m", "To_m", "Lith_Code", "Lithology"} <= mapped
            assert "Comment" in mapped  # the description column
    assert sum(1 for (_n, s) in sheets if s == "Interval log") == 2
    # intensity columns named like element symbols (Cl / Mo / Li ...) never make a log a pXRF table
    assert not res.by_kind("pxrf")


def test_layout_b_depths_written_as_text_are_read(logs):
    a, b = logs["holes"]
    g = logs["geo"]
    rows = g[(g["Hole_ID"] == b) & (g["Source_Sheet"] == "Interval log")]
    assert len(rows) == len(wl.log_intervals(b, EOH, 101))
    assert rows["From_m"].min() == 0.0 and rows["To_m"].max() == pytest.approx(EOH)


# ------------------------------------------------------------------ one log per hole
def test_the_interval_log_sheet_is_chosen_over_unit_run_and_structure_sheets(logs):
    lith, rep, issues = select_lithology(logs["geo"], {}, {h: EOH for h in logs["holes"]})
    assert {r["hole"] for r in rep} == set(logs["holes"])
    for r in rep:
        assert r["sheet"] == "Interval log", r
        assert r["other_sheets"] and "Interval log" not in r["other_sheets"]
        assert r["gaps"] == 0 and r["overlaps"] == 0 and r["invalid"] == 0 and r["beyond_eoh_m"] == 0
    a, b = logs["holes"]
    for h, seed in ((a, 100), (b, 101)):
        truth = wl.log_intervals(h, EOH, seed)
        got = lith[lith["Hole_ID"] == h].sort_values("From_m")
        assert len(got) == len(truth)
        assert list(got["Lith_Key"]) == [c for (_f, _t, c, _r, _u) in truth]
        assert got["From_m"].tolist() == pytest.approx([f for (f, *_x) in truth])
    assert not [i for i in issues if i.code.startswith("LITHOLOGY_")]


def test_the_latest_revision_wins_and_the_others_are_listed_as_superseded():
    h = list(wl.holes(4))[0]
    old = [(0.0, 50.0, "DIO", "Diorite", 1), (50.0, 100.0, "DIO", "Diorite", 1)]
    d = f"Z/{h}/04. Geological Logging"
    files = {f"{d}/{h}_Geological_Log_Rev1.xlsx": wl.geology_log(h, EOH, 7, "A", intervals=old),
             f"{d}/{h}_Geological_Log_Rev2.xlsx": wl.geology_log(h, EOH, 7, "A", intervals=old[:1])}
    _res, geo = _geology(files, [h])
    lith, rep, _ = select_lithology(geo, {}, {h: EOH})
    assert rep[0]["file"].endswith("_Rev2.xlsx") and rep[0]["choice"] == "revision"  # never "most rows"
    assert [Path(p).name for p in rep[0]["superseded"]] == [f"{h}_Geological_Log_Rev1.xlsx"]
    assert len(lith) == 1


def test_without_revisions_the_most_recently_modified_file_wins():
    h = list(wl.holes(4))[0]
    d = f"Z/{h}/04. Geological Logging"
    long = [(0.0, 10.0, "GD", "Granodiorite", 1), (10.0, 20.0, "SK", "Skarn", 2)]
    files = {f"{d}/{h}_Geological_Log.xlsx": wl.geology_log(h, EOH, 7, "A", intervals=long),
             f"{d}/{h}_Geological_Log_geologist.xlsx": wl.geology_log(h, EOH, 7, "A", intervals=long[:1])}
    _res, geo = _geology(files, [h])
    ids = {n: i for i, n in zip(geo["Source_File_ID"], geo["Source_File_Name"])}
    newer = next(i for n, i in ids.items() if n.endswith("_geologist.xlsx"))
    older = next(i for n, i in ids.items() if not n.endswith("_geologist.xlsx"))
    _lith, rep, _ = select_lithology(geo, {newer: "2026-06-02T00:00:00Z", older: "2026-01-01T00:00:00Z"}, {})
    assert rep[0]["file"].endswith("_geologist.xlsx") and rep[0]["choice"] == "latest"


@pytest.mark.parametrize("name,rev", [("X_Geological_Log_Rev2.xlsx", 2), ("X_Rev1.xlsx", 1), ("X rev.3.xlsx", 3),
                                      ("X_v3.xlsx", 3), ("X_Revision 4.xlsx", 4), ("X_Geological_Log.xlsx", 0),
                                      ("X_geologist.xlsx", 0), ("Prev2.xlsx", 0), ("2026 Drill v2/X.xlsx", 0),
                                      ("Logs/v3/X_Rev1.xlsx", 1)])
def test_revision_numbers_are_read_from_the_file_name_only(name, rev):
    assert revision(name) == rev


def _rows(hole, spans, sheet="Interval log", fid="f1"):
    return pd.DataFrame([{"Hole_ID": hole, "From_m": a, "To_m": b, "Lithology": "Diorite", "Lith_Code": "DIO",
                          "Comment": None, "Source_File_ID": fid, "Source_File_Name": f"{hole}_Geological_Log.xlsx",
                          "Source_Sheet": sheet, "Source_Row": k + 3} for k, (a, b) in enumerate(spans)])


def test_gaps_overlaps_invalid_and_beyond_eoh_are_reported_and_invalid_rows_are_not_drawn():
    geo = _rows("WLDH2601", [(0, 10), (12, 20), (18, 25), (30, 30), (40, 35), (25, 104)])
    lith, rep, issues = select_lithology(geo, {}, {"WLDH2601": 100.0})
    r = rep[0]
    assert r["invalid"] == 2 and len(lith) == 4  # To <= From: reported, never drawn
    assert r["gaps"] == 1 and r["gap_m"] == pytest.approx(2.0)
    assert r["overlaps"] == 1
    assert r["beyond_eoh_m"] == pytest.approx(4.0) and r["eoh_m"] == 100.0
    codes = {i.code for i in issues}
    assert {"LITHOLOGY_INVALID_INTERVAL", "LITHOLOGY_OVERLAP", "LITHOLOGY_BEYOND_EOH"} <= codes
    st = lithology_status(rep, {"WLDH2601"})
    assert st["status"] == "LITHOLOGY_PARTIAL" and st["holes"] == 1 and st["intervals"] == 4


def test_status_names_holes_without_a_log_and_logs_without_a_hole():
    rep = select_lithology(pd.concat([_rows("WLDH2601", [(0, 5)]), _rows("WLDH2699", [(0, 5)], fid="f2")]),
                           {}, {})[1]
    st = lithology_status(rep, {"WLDH2601", "WLDH2602"})
    assert st["status"] == "LITHOLOGY_READY" and st["holes_without_log"] == 1 and st["logs_without_hole"] == 1
    assert lithology_status([], {"WLDH2601"})["status"] == "NOT_FOUND"
    assert lithology_status(rep[1:], {"WLDH2601"})["status"] == "NOT_DRAWN"


# ------------------------------------------------------------------ colours and payload
def test_colours_come_from_the_rules_by_name_then_code_and_unmatched_keys_take_the_fallback_in_order():
    cfg = config.visualization()["lithology"]
    out = lithology_colors([("GD", "Granodiorite"), ("XQ1", ""), ("SK", ""), ("ZZ", "Unnamed unit"),
                            ("SL", "Sand (cover)"), ("LS", "Limestone (marbleised)")], cfg)
    rules = {r["match"]: r["color"] for r in cfg["rules"]}
    pick = lambda word: next(c for m, c in rules.items() if re.search(m, word, re.I))  # noqa: E731
    assert out["GD"] == pick("granodiorite") and out["SK"] == pick("sk")  # code-only rule
    assert out["SL"] == pick("cover") and out["LS"] == pick("limestone")
    assert out["XQ1"] == cfg["fallback"][0] and out["ZZ"] == cfg["fallback"][1]
    assert lith_key("gd", "Granodiorite") == "GD" and lith_key(None, " Diorite ") == lith_key(None, "diorite") == "DIORITE"


def test_payload_block_orders_codes_by_thickness_and_keeps_only_modelled_holes():
    geo = pd.concat([_rows("WLDH2601", [(0, 10), (10, 50)]), _rows("WLDH2699", [(0, 99)], fid="f2")])
    geo.loc[geo.index[0], ["Lith_Code", "Lithology", "Comment"]] = ["SL", "Sand (cover)", "x" * 900]
    lith, rep, _ = select_lithology(geo, {}, {})
    cfg = dict(config.visualization()["lithology"])
    b = lithology_block(lith, rep, {"WLDH2601": 0}, cfg)
    assert [c["key"] for c in b["codes"]] == ["DIO", "SL"]  # thickest first; the unmodelled hole is left out
    assert b["codes"][0]["thickness_m"] == 40.0 and b["codes"][0]["holes"] == 1
    I = b["intervals"]
    assert I["hole"] == [0, 0] and I["code"] == [1, 0] and I["from"] == [0.0, 10.0]
    assert len(I["desc"][0]) == cfg["max_description_chars"] and I["desc"][0].endswith("…") and I["desc"][1] == ""
    assert lithology_block(None, [], {}, cfg)["codes"] == []


# ------------------------------------------------------------------ page module (Node)
LITH_JS = r"""
const L = require(process.argv[1]);
const I = {hole:[0,0,0,1,0], from:[0,3.5,10,0,20], to:[3.5,10,15,5,30], code:[0,1,0,2,1], desc:["","","","",""]};
const ix = L.indexByHole(I);
const out = {};
out.at = [0,3.4,3.5,9.99,10,15,17,30,31].map(d=>L.atDepth(ix,I,0,d));
out.at1 = L.atDepth(ix,I,1,5); out.at2 = L.atDepth(ix,I,2,1);
const seg = L.segments(I, 3, h=>h===0, (h,a,b)=>L.pointsAlong([0,5,12,40], d=>[d,0,-d], a, b));
out.seg = seg;
const R = {hole:[0,0,0,1,2,0], depth:[1,4,17,2,3,25], from:[null,null,null,null,null,24], to:[null,null,null,null,null,26]};
out.stats = L.statsByLithology(I, ix, R, [0,1,2,3,4,5],[0,1,3],[5],[10,20,null,5,null,null], 3);
const O = {hole:[0,0], from:[0,5], to:[10,8], code:[0,1], desc:["",""]};
out.overlap = L.atDepth(L.indexByHole(O), O, 0, 6);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def js():
    if not NODE:
        pytest.skip("node is not installed")
    r = subprocess.run([NODE, "-e", LITH_JS, str(STATIC / "lithology.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_page_lookup_by_depth_never_fills_gaps(js):
    assert js["at"] == [0, 0, 1, 1, 2, -1, -1, 4, -1]  # From <= d < To; the last interval includes its To
    assert js["at1"] == 3 and js["at2"] == -1
    assert js["overlap"] == 0  # overlapping intervals: the earliest by From


def test_page_draws_one_group_per_code_never_one_per_interval(js):
    seg = js["seg"]
    assert [g["code"] for g in seg] == [0, 1]  # code 2 is in an invisible hole
    assert len(seg) <= 3
    g0 = seg[0]
    assert g0["x"] == [0, 3.5, None, 10, 12, 15, None]  # trace stations inside an interval are followed
    assert g0["k"] == [0, 0, None, 2, 2, 2, None]


def test_page_statistics_count_lod_and_missing_separately(js):
    st = js["stats"]
    rows = {r["code"]: r for r in st["rows"]}
    assert rows[0]["valid"] == 1 and rows[0]["median"] == 10
    assert rows[1]["readings"] == 2 and rows[1]["valid"] == 1 and rows[1]["lod"] == 1 and rows[1]["max"] == 20
    assert rows[2]["valid"] == 1
    assert st["no_log"] == 1 and st["not_logged"] == 1  # never assigned to a neighbouring interval


def test_page_wiring_and_dynamic_i18n_keys():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'src="static/lithology.js"' in html and 'data-tab="lith"' in html and 'id="cLith"' in html
    assert html.index("lithology.js") < html.index("app.js")
    text = (STATIC / "i18n.js").read_text(encoding="utf-8")
    mn, en = text[text.index("mn: {"):text.index("en: {")], text[text.index("en: {"):]
    keys = ({f"lith_st_{s}" for s in ("LITHOLOGY_READY", "LITHOLOGY_PARTIAL", "NOT_DRAWN", "NOT_FOUND")}
            | {f"lith_choice_{c}" for c in ("revision", "latest", "most_intervals", "only")})
    for k in keys:
        assert re.search(rf"\b{k}:", mn) and re.search(rf"\b{k}:", en), k
    assert "lith_st_${" in app and "lith_choice_${" in app
    # interval text reaches the page only through esc(); colours only after a hex check
    assert "safeColor(" in app and "wrapHover(I.desc[k]" in app


# ------------------------------------------------------------------ engine end to end
@pytest.fixture(scope="module")
def run12():
    res = process(InMemoryConnector(wl.FOLDER_ID, wl.NAME, wl.project_files(12)), ProcessRequest(source_url=wl.URL))
    assert res.ok, res.message
    return res


def test_engine_draws_one_log_per_logged_hole_and_keeps_every_pxrf_reading(run12):
    s = run12.summary
    assert s["readings_total"] == wl.expected_counts(12)["readings"]  # logs add no readings
    lit = s["lithology"]
    logged = [h for i, h in enumerate(wl.holes(12)) if i % 4 == 0]
    assert lit["status"] == "LITHOLOGY_READY" and lit["holes"] == len(logged) and lit["holes_without_log"] == 12 - 3
    assert s["statuses"]["lithology"]["status"] == "LITHOLOGY_READY"
    p = run12.payload["lithology"]
    assert {r["hole"] for r in p["report"]} == set(logged)
    assert all(r["sheet"] == "Interval log" for r in p["report"])
    rev = next(r for r in p["report"] if r["superseded"])
    assert rev["file"].endswith("_Rev2.xlsx") and rev["choice"] == "revision"
    assert len(p["intervals"]["hole"]) == lit["intervals"] and len(p["codes"]) <= len(wl.LITH_UNITS) + 1
    assert all(re.fullmatch(r"#[0-9A-Fa-f]{6}", c["color"]) for c in p["codes"])


def test_traces_reach_the_deepest_logged_interval(run12):
    P = run12.payload
    I = P["lithology"]["intervals"]
    deepest: dict[int, float] = {}
    for h, b in zip(I["hole"], I["to"]):
        deepest[h] = max(deepest.get(h, 0.0), b)
    tr: dict[int, float] = {}
    for h, d in zip(P["traces"]["hole"], P["traces"]["depth"]):
        tr[h] = max(tr.get(h, 0.0), d)
    for h, d in deepest.items():
        assert tr[h] >= d - 1e-6
