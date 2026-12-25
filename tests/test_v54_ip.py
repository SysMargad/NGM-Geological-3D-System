"""v5.4 IP 3D inversion grids: discovery of the geophysics folders, the bounded scan, ranged inspection, the
streamed load with the lateral / DOI masks (counts checked against the fixture computed independently), the
position check against the drillholes, the page block, the server endpoints and the page module (Node).
SYNTHETIC data only (tests/fixtures/workload.py)."""
from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.discovery.targeted import locate
from ngm3d.geophysics import ip_grid as ig
from tests.fixtures import workload as w

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "ngm3d" / "dashboard" / "static"
NODE = shutil.which("node") or (r"C:\Program Files\nodejs\node.exe" if Path(r"C:\Program Files\nodejs\node.exe").exists()
                                else None)
HOLES = [{"e": e, "n": n} for e, n, *_ in w.holes(12).values()]


def _patch_cfg(monkeypatch, **kw):
    base = ig.cfg()
    monkeypatch.setattr(ig, "cfg", lambda: {**base, **kw})


def _grid_con(files: dict[str, bytes]) -> InMemoryConnector:
    return InMemoryConnector("1FixtureIpFolder000000000000", "Fixture IP", files)


def _one(con: InMemoryConnector, name: str):
    return next(f for f in con.list_files(con.resolve(f"https://drive.google.com/drive/folders/{con.folder_id}"))
                if f.name == name)


@pytest.fixture(scope="module")
def main_grid():
    con = _grid_con({f"{w.IP_DIR}/{w.IP_NAME}": w.ip_files()[f"{w.IP_DIR}/{w.IP_NAME}"]})
    sf = _one(con, w.IP_NAME)
    return con, sf


# ------------------------------------------------------------------ discovery and scan
def test_plan_notes_geophysics_folders_without_reading_them():
    con = w.connector(n_holes=12)
    root = con.resolve(w.URL)
    plan = locate(con, root)
    assert [p for _, p in plan.geophysics] == ["06. Geophysics"]
    assert "06. Geophysics" in plan.report()["geophysics_folders"]


def test_targeted_plan_records_geophysics_next_to_the_drilling_folder():
    files = {f"Drilling/{k}": v for k, v in w.project_files(12, ip=False).items()}
    files.update({k: v for k, v in w.ip_files().items() if "Far" not in k})
    con = _grid_con(files)
    plan = locate(con, con.resolve(f"https://drive.google.com/drive/folders/{con.folder_id}"))
    assert plan.mode == "targeted" and [p for _, p in plan.drilling] == ["Drilling"]
    assert [p for _, p in plan.geophysics] == ["06. Geophysics"]


def test_scan_finds_3d_grids_skips_2d_sections_and_is_bounded(monkeypatch):
    con = w.connector(n_holes=12)
    root = con.resolve(w.URL)
    plan = locate(con, root)
    sc = ig.scan(con, root, plan.geophysics)
    assert sorted(g.name for g in sc.grids) == sorted([w.IP_NAME, w.IP_FAR_NAME])
    assert any(p.endswith("02_2D") for p in sc.skipped)  # the 2D section folder is not entered
    assert not sc.stopped
    _patch_cfg(monkeypatch, max_depth=8)  # a real delivery nests the model folder nine levels down
    shallow = ig.scan(con, root, plan.geophysics)
    assert w.IP_NAME not in [g.name for g in shallow.grids] and shallow.unscanned  # missed - and said so
    _patch_cfg(monkeypatch, max_folders=2)
    small = ig.scan(con, root, plan.geophysics)
    assert small.stopped and small.unscanned and small.folders_listed == 2  # reported, never treated as empty


def test_grid_file_names():
    mk = lambda n: type("F", (), {"name": n})()  # noqa: E731
    assert ig.is_grid_file(mk("Area_3D_A_grid_25x25x5m.csv"))
    assert ig.is_grid_file(mk("grid_3d_model.csv"))
    assert not ig.is_grid_file(mk("L1_section_grid_A_B_DOI_targets.csv"))
    assert not ig.is_grid_file(mk("Area_3D_A_grid_25x25x5m.vtk"))
    assert not ig.is_grid_file(mk("x3dgrid.csv"))


# ------------------------------------------------------------------ inspect
def test_inspect_reads_header_and_extent_from_two_ranges(main_grid):
    con, sf = main_grid
    con.range_bytes = 0
    m = ig.inspect(con, sf)
    assert m["status"] == "READY" and m["spacing"] == [25.0, 25.0, 5.0]
    assert m["columns"]["eta"] == "eta_mVV" and m["columns"]["lateral"] == "in_lateral_mask"
    assert m["columns"]["doi"] == "inside_DOI_ip" and m["columns"]["lrho"] == "log10_rho"
    cx, cy = w.CLUSTERS[0]
    assert m["extent_approx"]["e"] == [cx - w.IP_HALF_M, cx + w.IP_HALF_M] and m["extent_approx"]["approximate"]
    assert con.range_bytes <= 2 * 64 * 1024  # header + tail only


def test_inspect_rejects_tables_that_are_not_grids():
    con = _grid_con({"g/Other_3D_grid.csv": b"Hole,From,To\nA,0,1\n", "g/Depth_only_3D_grid.csv":
                     b"E,N,depth_m,eta\n1,2,3,4\n"})
    a = ig.inspect(con, _one(con, "Other_3D_grid.csv"))
    assert a["status"] == "NOT_A_GRID" and "eta" in a["reason"]
    b = ig.inspect(con, _one(con, "Depth_only_3D_grid.csv"))
    assert b["status"] == "NO_ELEVATION"  # depth only: never placed on a guessed surface


# ------------------------------------------------------------------ load
def test_load_streams_in_chunks_and_applies_masks(main_grid, monkeypatch):
    con, sf = main_grid
    _patch_cfg(monkeypatch, chunk_mb=0.25)
    monkeypatch.setattr(con, "fetch", lambda f: (_ for _ in ()).throw(AssertionError("whole-file read")))
    before = con.counters["requests"]
    g = ig.load(con, sf, ig.inspect(con, sf))
    exp = w.ip_expected()
    r = g.report
    assert (r["rows"], r["outside_lateral"], r["below_doi"], r["cells"]) == (exp["rows"], exp["outside_lateral"],
                                                                           exp["below_doi"], exp["cells"])
    assert r["no_value"] == 0 and r["off_grid"] == 0 and r["masks"] == ["lateral", "doi"]
    assert con.counters["requests"] - before >= 18  # 4.8 MB in 0.25 MB ranges (+ inspect)
    assert g.ij.dtype == np.uint16 and g.z.dtype == np.float32 and g.eta.dtype == np.float32
    assert r["memory_mb"] < 1.0
    # surface-following mesh: elevations are not regular, the plan grid is - no cell rejected for it
    assert len(np.unique(np.round(g.z, 2))) > 100
    # every kept cell is a real cell of the file (centre = origin + index x spacing)
    cx, cy = w.CLUSTERS[0]
    assert g.origin[0] >= cx - w.IP_HALF_M and g.origin[1] >= cy - w.IP_HALF_M
    assert r["eta_stats"]["max"] > 25 and r["eta_stats"]["p50"] < 7  # the chargeable body is kept


def test_load_without_masks_keeps_all_and_reports_it():
    rows = ["E,N,Elevation,Chargeability,Resistivity"]
    rows += [f"{600000 + 25 * i},{5100000 + 25 * j},{1200 - 5 * k},{i + j},{100 * (k + 1)}"
             for i in range(4) for j in range(3) for k in range(2)]
    rows.append("600000,5100000,1190,,")  # a cell without a value: counted, not drawn
    con = _grid_con({"g/Simple_3D_grid.csv": ("\n".join(rows) + "\n").encode()})
    sf = _one(con, "Simple_3D_grid.csv")
    g = ig.load(con, sf, ig.inspect(con, sf))
    assert g.report["masks"] == [] and g.report["cells"] == 24 and g.report["no_value"] == 1
    assert g.report["spacing"][:2] == [25.0, 25.0] and g.report["spacing_source"] == "cell coordinates"
    assert np.allclose(sorted(set(np.round(10 ** g.lrho, 3))), [100.0, 200.0])  # rho (ohm m) kept as log10


def test_load_can_be_cancelled(main_grid, monkeypatch):
    con, sf = main_grid
    _patch_cfg(monkeypatch, chunk_mb=0.25)
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 3

    with pytest.raises(InterruptedError):
        ig.load(con, sf, ig.inspect(con, sf), cancelled=stop)


# ------------------------------------------------------------------ position and page block
def test_position_is_checked_against_the_drillholes_never_guessed():
    near = {"e": [601400.0, 602600.0], "n": [5102900.0, 5104100.0]}
    far = {"e": [641900.0, 642100.0], "n": [5143400.0, 5143600.0]}
    assert ig.position(near, HOLES)["status"] == "AT_DRILLHOLES"
    p = ig.position(far, HOLES)
    assert p["status"] == "AWAY_FROM_DRILLHOLES" and p["distance_km"] > 40 and "not drawn" in p["reason"]
    assert ig.position(near, [])["status"] == "POSITION_UNKNOWN"


def test_grid_block_threshold_cap_and_below(main_grid):
    con, sf = main_grid
    g = ig.load(con, sf, ig.inspect(con, sf))
    b = ig.grid_block(g, "g1", "eta")
    assert b["vmin"] == pytest.approx(g.report["eta_stats"]["p90"], abs=1e-3)
    v = np.frombuffer(__import__("base64").b64decode(b["v"]), "<f4")
    assert len(v) == b["n"] and (v >= b["vmin"] - 1e-6).all() and b["left_out"] == 0
    capped = ig.grid_block(g, "g1", "eta", vmin=0.0, max_points=500)
    vc = np.frombuffer(__import__("base64").b64decode(capped["v"]), "<f4")
    assert capped["n"] == 500 and capped["left_out"] == g.report["cells"] - 500
    assert vc.min() >= np.sort(g.eta)[-500] - 1e-6  # the highest values are the ones kept
    lo = ig.grid_block(g, "g1", "rho", below=True)
    vl = np.frombuffer(__import__("base64").b64decode(lo["v"]), "<f4")
    assert lo["below"] and (vl <= lo["vmin"] + 1e-6).all() and lo["n"] > 0


# ------------------------------------------------------------------ engine and server
def test_processing_never_reads_the_grid_files_and_seeds_the_scan():
    from ngm3d.engine import ProcessRequest, process

    con = w.connector(n_holes=12)
    proj = con.folders[w.FOLDER_ID]
    read: list[str] = []
    f0, r0 = proj.fetch, proj.fetch_range
    proj.fetch = lambda f: (read.append(f.name), f0(f))[1]
    proj.fetch_range = lambda f, a, b: (read.append(f.name), r0(f, a, b))[1]
    res = process(con, ProcessRequest(source_url=w.URL))
    assert res.ok
    assert not [n for n in read if "grid" in n.lower()]  # the model run does not read IP files
    assert [p for _, p in res.ip_seed["folders"]] == ["06. Geophysics"] and res.ip_seed["root"] is not None
    assert "ip_seed" not in json.dumps(res.summary, default=str)


def test_server_scan_load_and_grid(isolated_tempdir):
    from ngm3d.dashboard.server import make_server
    from tests.test_server import Browser

    srv = make_server("127.0.0.1", 0, {"NGM_AUTH_MODE": "demo"}, connector_factory=lambda s: w.connector(n_holes=12))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        b = Browser(f"http://127.0.0.1:{srv.server_address[1]}")
        b.json("/api/session")
        assert b.json("/api/ip")[1]["state"] == "no_model"
        assert b.post("/api/ip", {"action": "scan"})[0] == 409
        code, r = b.post("/api/process", {"source_url": w.URL})
        assert code == 200 and r["ok"], r

        def wait():
            for _ in range(200):
                info = b.json("/api/ip")[1]
                if info["state"] not in ("scanning", "loading"):
                    return info
                time.sleep(0.1)
            raise AssertionError("IP step did not finish")

        assert b.post("/api/ip", {"action": "scan"})[0] == 202
        info = wait()
        raw = json.dumps(info)
        assert w.FOLDER_ID not in raw and "path:" not in raw  # no folder / file IDs leave the server
        by = {e["name"]: e for e in info["entries"]}
        assert by[w.IP_NAME]["state"] == "available" and by[w.IP_FAR_NAME]["state"] == "not_drawn"
        assert b.post("/api/ip", {"action": "load", "key": by[w.IP_FAR_NAME]["key"]})[0] == 409
        key = by[w.IP_NAME]["key"]
        assert b.post("/api/ip", {"action": "load", "key": key})[0] == 202
        info = wait()
        assert info["loaded"] == [key] and info["error"] is None
        rep = next(e for e in info["entries"] if e["key"] == key)["report"]
        assert rep["cells"] == w.ip_expected()["cells"]
        code, hdrs, body = b.req(f"/api/ip_grid?key={key}&prop=rho&below=1")
        blk = json.loads(gzip.decompress(body))
        assert code == 200 and blk["prop"] == "rho" and blk["below"] and blk["n"] > 0
        assert hdrs.get("Cache-Control", "").startswith("no-store")
        assert b.req("/api/ip_grid?key=g99")[0] == 404
        assert b.req(f"/api/ip_grid?key={key}&vmin=abc")[0] == 400
        assert b.post("/api/ip", {"action": "unload", "key": key})[1]["loaded"] == []
        assert b.post("/api/clear", {})[0] == 200
        assert b.json("/api/ip")[1]["state"] == "no_model"
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ page
IP_JS = r"""
const IP = require(process.argv[1]);
const ij = new Uint16Array([0, 0, 2, 1, 5, 3]), z = new Float32Array([1200, 1195.5, 1180]), v = new Float32Array([6, 9, 30]);
const b64 = (a) => Buffer.from(a.buffer).toString("base64");
const d = IP.decode({ n: 3, origin: [600000, 5100000], spacing: [25, 25, 5], ij: b64(ij), z: b64(z), v: b64(v), depth: null });
const out = { e: Array.from(d.e), n: Array.from(d.n), z: Array.from(d.z), v: Array.from(d.v), depth: d.depth };
out.pick = IP.autoPick([
  { key: "g1", state: "available", status: "READY", position: { status: "AT_DRILLHOLES", distance_km: 0.5 }, size_mb: 10 },
  { key: "g2", state: "available", status: "READY", position: { status: "AT_DRILLHOLES", distance_km: 0 }, size_mb: 50 },
  { key: "g3", state: "not_drawn", status: "READY", position: { status: "AWAY_FROM_DRILLHOLES", distance_km: 40 }, size_mb: 1 },
  { key: "g4", state: "available", status: "READY", position: { status: "AT_DRILLHOLES", distance_km: 0 }, size_mb: 20 }], 2, []);
out.pickLoaded = IP.autoPick([{ key: "g1", state: "available", status: "READY", position: { status: "AT_DRILLHOLES" } }], 2, ["g9", "g8"]);
out.thr = IP.defaultThreshold({ eta_stats: { min: 1, p50: 5, p90: 9, max: 30 } }, "eta", false);
out.rho = IP.display("rho", 2);
out.range = IP.range(new Float32Array([1, 2, 3, 4, 100]));
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_page_module_decodes_cells_and_picks_grids():
    r = subprocess.run([NODE, "-e", IP_JS, str(STATIC / "ip_grid.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    assert o["e"] == [600000, 600050, 600125] and o["n"] == [5100000, 5100025, 5100075]
    assert o["z"] == [1200, 1195.5, 1180] and o["v"] == [6, 9, 30] and o["depth"] is None
    assert o["pick"] == ["g4", "g2"] and o["pickLoaded"] == []  # nearest + smaller first; limit counts loaded
    assert o["thr"] == 9 and o["rho"] == 100


def test_page_wiring_and_i18n():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'src="static/ip_grid.js"' in html and 'data-tab="ip"' in html and 'id="ipGrp"' in html
    assert html.index("static/ip_grid.js") < html.index("static/app.js")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "traces.push(...ip3D())" in app and "ipAfterModel()" in app
    i18n = (STATIC / "i18n.js").read_text(encoding="utf-8")
    keys = ["ip_state_available", "ip_state_loaded", "ip_state_not_drawn", "ip_thr_note_eta", "ip_thr_note_rho"]
    keys += [f"ip_pos_{s}" for s in ("AT_DRILLHOLES", "AWAY_FROM_DRILLHOLES", "POSITION_UNKNOWN", "NOT_CHECKED")]
    keys += [f"ip_err_{c}" for c in ("CANCELLED", "MEMORY_BUDGET", "NO_SESSION_CONTEXT", "IP_FAILED")]
    for k in keys:
        assert i18n.count(f"{k}:") == 2, k  # mn + en
