"""v4.4 targeted discovery, progressive loading and stage budgets (SYNTHETIC data only).

A large acquisition folder is planned from folder names: the drilling folder is read first and
the drillhole model is published before any terrain folder is listed; terrain is searched,
inspected and loaded afterwards for the selected area; every stage has its own time budget and
a stage that stops keeps what was done (PARTIAL_SUCCESS); terrain can be retried without
reading the drillhole files again; nothing is written anywhere.
"""

from __future__ import annotations

import re
import time

import pandas as pd
import pytest

pytest.importorskip("rasterio")

import ngm3d.engine as engine  # noqa: E402
from ngm3d.connectors.memory import InMemoryConnector  # noqa: E402
from ngm3d.dashboard.server import App, ServerConfig  # noqa: E402,F401
from ngm3d.dashboard.sessions import Session  # noqa: E402
from ngm3d.discovery.scope import ScanScope  # noqa: E402
from ngm3d.discovery.targeted import DRILLING, OTHER, RAW, SKIP, TERRAIN, folder_role, locate  # noqa: E402
from ngm3d.engine import ProcessRequest, StageClock, process, terrain_update  # noqa: E402
from ngm3d.terrain import build_terrain  # noqa: E402
from ngm3d.terrain.classify import descend_folder, keep_file  # noqa: E402
from tests.fixtures import synthetic as syn  # noqa: E402
from tests.test_drive_scope import MIMES, URL, DriveTree, drive  # noqa: E402,F401
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401
from tests.test_terrain_audit import MEASURED, X0, _collars, _con, geotiff, rgb, surface  # noqa: E402

DEM = geotiff(surface(), nodata=-9999.0)
ORTHO = geotiff(rgb(), dtype="uint8", photometric="RGB")
FEOX = geotiff(surface(offset=-1000.0), nodata=-9999.0)


def acquisition(photos: int = 30, docs: int = 20) -> dict[str, bytes]:
    """A Geological Data Acquisition folder: drilling data in '9. Drilling', drone rasters and
    photos, and many files of other topics that the drillhole model does not need."""
    files = {f"9. Drilling/{k}": v for k, v in syn.alpha_files().items()}
    files["6. Drone/UAV 2026/dem.tif"] = DEM
    files["6. Drone/UAV 2026/orthomosaic.tif"] = ORTHO
    files["6. Drone/UAV 2026/FeOx_index.tif"] = FEOX  # thematic product: listed, never read
    for i in range(photos):
        files[f"6. Drone/UAV 2026/Flight 1/IMG_{i:04d}.jpg"] = b"\xff\xd8 photo"
    files["0. Raw_Data/GPS/points.csv"] = b"Point,E,N\nP1,600100,5100200\n"
    for i in range(docs):
        files[f"1. Mapping & Sampling/Maps/sheet_{i}.pdf"] = b"%PDF-1.4 synthetic"
        files[f"3. Geochemistry/Soil/batch_{i}.csv"] = b"Sample,Cu ppm\nS1,12\n"
        files[f"5. Geophysics/Magnetics/line_{i}.csv"] = b"x,y,tmi\n1,2,3\n"
        files[f"4. Laboratory/Certificates/cert_{i}.pdf"] = b"%PDF-1.4 synthetic"
        files[f"2. Trenching/TR{i:02d}/log.csv"] = b"From,To,Lith\n0,1,X\n"
    files["11. Budget/costs.csv"] = b"a,b\n1,2\n"
    return files


def master(files: dict[str, bytes]) -> dict[str, bytes]:
    out = {f"1. Exploration Stage/1. Geological Data Acquisition/{k}": v for k, v in files.items()}
    out["2. Finance/invoice.csv"] = b"k,l\n1,2\n"
    out["Reports/annual.pdf"] = b"%PDF-1.4"
    return out


class Mem(InMemoryConnector):
    """In-memory connector that records which files were downloaded and range-read."""

    def __init__(self, name: str, files: dict[str, bytes]):
        super().__init__(syn.ALPHA_FOLDER_ID, name, files)
        self.fetched: list[str] = []
        self.ranged: list[str] = []

    def fetch(self, sf):
        self.fetched.append(sf.full_path)
        return super().fetch(sf)

    def fetch_range(self, sf, start, end):
        if sf.full_path not in self.ranged:
            self.ranged.append(sf.full_path)
        return super().fetch_range(sf, start, end)


def req(**kw) -> ProcessRequest:
    return ProcessRequest(source_url=syn.ALPHA_URL, **kw)


KEYS = ("holes_collar", "holes_with_pxrf", "holes_in_3d", "readings_total", "readings_valid", "pxrf_values",
        "holes_absolute_3d", "collars_dem_derived")


def counts(res) -> dict:
    return {k: res.summary.get(k) for k in KEYS}


@pytest.fixture(scope="module")
def baseline():
    """The drilling folder linked directly, with the same drone rasters (v4.3 behaviour)."""
    files = {**syn.alpha_files(), "UAV 2026/dem.tif": DEM, "UAV 2026/orthomosaic.tif": ORTHO}
    res = process(Mem("9. Drilling", files), req())
    assert res.ok and res.summary["terrain_status"] == "READY"
    return counts(res)


# ----------------------------------------------------------------------------- folder roles / plan
@pytest.mark.parametrize("name,role", [
    ("9. Drilling", DRILLING), ("Өрөмдлөг", DRILLING), ("Drillholes 2026", DRILLING), ("06_Drone", TERRAIN),
    ("UAV 2026", TERRAIN), ("DEM", TERRAIN), ("Orthophoto", TERRAIN), ("0. Raw_Data", RAW),
    ("1. Mapping & Sampling", OTHER), ("3. Geochemistry", OTHER), ("4. Laboratory", OTHER), ("2. Trenching", OTHER),
    ("5. Geophysics", OTHER), ("11. Budget", SKIP), ("1. Geological Data Acquisition", "neutral"),
])
def test_folder_roles(name, role):
    assert folder_role(name) == role


def test_plan_of_an_acquisition_folder():
    con = Mem("1. Geological Data Acquisition", acquisition())
    plan = locate(con, con.resolve(syn.ALPHA_URL))
    assert plan.mode == "targeted" and [p for _, p in plan.drilling] == ["9. Drilling"]
    assert [t["path"] for t in plan.terrain] == ["6. Drone", "0. Raw_Data"]  # drone before raw data
    assert sorted(plan.other_topics) == ["1. Mapping & Sampling", "2. Trenching", "3. Geochemistry", "4. Laboratory",
                                         "5. Geophysics"]
    assert plan.skipped == 1 and plan.folders_listed == 1  # one listing request located everything


def test_plan_of_a_master_project_and_of_a_drilling_folder():
    con = Mem("Project 2026", master(acquisition()))
    plan = locate(con, con.resolve(syn.ALPHA_URL))
    gda = "1. Exploration Stage/1. Geological Data Acquisition"
    assert plan.mode == "targeted" and [p for _, p in plan.drilling] == [f"{gda}/9. Drilling"]
    assert plan.folders_listed == 3 and "Reports" in plan.other_topics
    con = Mem("Fixture holes", syn.alpha_files())  # a drilling folder with a neutral name: found by content
    plan = locate(con, con.resolve(syn.ALPHA_URL))
    assert plan.mode == "drilling_root" and "drillhole_folders" in plan.cues


def test_no_drilling_folder_falls_back_to_a_full_scan():
    con = Mem("Some folder", {"a/notes.txt": b"x", "b/c/table.csv": b"a,b\n1,2\n"})
    assert locate(con, con.resolve(syn.ALPHA_URL)).mode == "full"


# ----------------------------------------------------------------------------- large folder, early model
@pytest.mark.parametrize("wrap", [lambda f: f, master], ids=["acquisition", "master"])
def test_large_acquisition_folder_reads_only_the_drilling_data(wrap, baseline):
    con = Mem("Project", wrap(acquisition()))
    at: dict[str, tuple] = {}

    def progress(stage, detail):  # what had been downloaded / range-read when each stage started
        at.setdefault(stage, (list(con.fetched), list(con.ranged)))
    res = process(con, req(), progress=progress)
    assert res.ok and res.summary["run_status"] == "COMPLETE_SUCCESS", res.message
    assert counts(res) == baseline  # same model as the drilling folder linked directly
    fetched = list(con.fetched)
    assert fetched and all("9. Drilling/" in p for p in fetched)  # nothing else downloaded
    # v5.2 order: the collar tables, then the DEM / orthophoto (ranges), then the pXRF tables
    f_dem, r_dem = at["terrain_inspect"]
    assert f_dem and all("collar" in p.lower() or "survey" in p.lower() for p in f_dem) and r_dem == []
    f_pxrf, r_pxrf = at["read_tables"]
    assert {p.rsplit("/", 1)[-1] for p in r_pxrf} == {"dem.tif", "orthomosaic.tif"} and f_pxrf == f_dem
    assert res.summary["collars_dem_derived"] == 1  # applied once, in the one model build
    assert set(con.fetched) == set(fetched)  # terrain reads ranges only, never whole files
    assert {p.rsplit("/", 1)[-1] for p in con.ranged} == {"dem.tif", "orthomosaic.tif"}  # FeOx never opened
    plan = res.discovery["plan"]
    assert plan["mode"] == "targeted" and len([p for p in plan["other_topics"] if p != "Reports"]) == 5
    files = {f["path"] for f in res.discovery["listing"].get("files", [])} if "files" in res.discovery["listing"] else set()
    assert not any("Geochemistry" in p or "Geophysics" in p or "Trenching" in p for p in files)


def test_v52_terrain_is_read_after_the_collars_and_before_pxrf(baseline):
    con = Mem("1. Geological Data Acquisition", acquisition())
    stages: list[str] = []
    marks = []
    res = process(con, req(), progress=lambda s, d: stages.append(s), on_model=lambda r: marks.append(len(stages)))
    first = {s: stages.index(s) for s in dict.fromkeys(stages)}
    order = ["discover_drillholes", "terrain_search", "read_collars", "normalise_collars", "terrain_inspect",
             "terrain_elevations", "terrain_dem", "terrain_ortho", "build_geometry", "read_tables", "normalise",
             "qaqc_xyz", "build_model"]
    assert [first[s] for s in order] == sorted(first[s] for s in order), stages
    assert marks == []  # the model is built once, with its terrain - no drillhole-only model first
    rep = {s["key"]: s for s in res.diagnostic["stages"]}
    assert set(rep) == set("ABCDEFG") and all(s["status"] == "DONE" for s in rep.values()), rep
    assert rep["D"]["files"] >= 3 and rep["B"]["files"] >= 8
    tl = res.discovery["terrain_listing"]
    assert tl["kept"] == 3  # dem, ortho, FeOx: photos and the GPS table are not terrain files
    assert res.summary["terrain_status"] == "READY" and res.summary["collars_dem_derived"] == 1
    rs = {x["key"]: x for x in res.run_stages["stages"]}
    assert all(x["state"] == "COMPLETED" for x in rs.values()), [(k, x["state"], x["reason"]) for k, x in rs.items()]
    assert rs["dem"]["order"] < rs["geometry"]["order"] < rs["pxrf"]["order"] < rs["unified"]["order"]


# ----------------------------------------------------------------------------- Drive: requests and photo folders
class PagedTree(DriveTree):
    """DriveTree with Drive-style paging (pageSize) and image MIME types."""

    def respond(self, kind, kw):
        out = super().respond(kind, kw)
        if kind != "list":
            return out
        size = int(kw.get("pageSize") or 100)
        start = int(kw.get("pageToken") or 0)
        items = out["files"]
        for m in items:
            if m["name"].lower().endswith(".jpg"):
                m["mimeType"] = "image/jpeg"
        page = {"files": items[start:start + size]}
        if start + size < len(items):
            page["nextPageToken"] = str(start + size)
        return page


@pytest.fixture
def paged(drive, monkeypatch):  # noqa: F811
    import tests.test_drive_scope as tds
    monkeypatch.setattr(tds, "DriveTree", PagedTree)

    def make(root_name, files, **kw):
        svc = PagedTree(root_name, files, **kw)
        from ngm3d.connectors.gdrive import GoogleDriveConnector
        return svc, GoogleDriveConnector(svc, user_email="viewer@example.org", sleep=lambda s: None)
    return make


def _requests(svc, kind=None):
    return [c for c in svc.calls if kind is None or c[0] == kind]


def test_requests_before_the_first_model_v43_scope_vs_v44(paged):
    """Measured on the synthetic acquisition folder: listing requests and downloads before the
    drillhole model, the v4.3 full-hierarchy scope against the v4.4 targeted scan."""
    files = acquisition(photos=450, docs=40)
    svc, con = paged("1. Geological Data Acquisition", files)
    stats: dict = {}
    full = con.list_tree(con.resolve(URL), keep_file, descend_folder, stats, scope=ScanScope())
    v43_lists = len(_requests(svc, "list"))
    v43_tables = sum(1 for f in full if f.extension in (".csv", ".xlsx") or f.is_google_sheet)

    svc, con = paged("1. Geological Data Acquisition", files)
    at_model = {}

    def progress(stage, detail):  # v5.2: the model is built once, after the terrain - measured when it starts
        if stage == "build_model" and not at_model:
            # table downloads only: the DEM / orthophoto range reads now come before the model (v5.2)
            tables = [c for c in _requests(svc) if c[0] in ("get_media", "export_media")
                      and not svc.path_of.get(c[1].get("fileId"), "").lower().endswith((".tif", ".tiff"))]
            at_model.update(lists=len(_requests(svc, "list")), media=len(tables))
    res = process(con, ProcessRequest(source_url=URL), progress=progress)
    assert res.ok and res.summary["holes_absolute_3d"] == 6
    assert at_model["lists"] < v43_lists / 2, (at_model, v43_lists)
    assert at_model["media"] < v43_tables, (at_model, v43_tables)
    a = next(s for s in res.diagnostic["stages"] if s["key"] == "A")
    assert a["requests"] >= 1 and a["folders"] is not None


def test_photo_folder_is_not_paged_during_the_terrain_search(paged):
    svc, con = paged("1. Geological Data Acquisition", acquisition(photos=450, docs=2))
    res = process(con, ProcessRequest(source_url=URL))
    assert res.ok and res.summary["terrain_status"] == "READY"
    tl = res.discovery["terrain_listing"]
    assert tl["photo_folders"] and tl["photo_folders"][0].endswith("Flight 1")
    flight = [kw for k, kw in svc.calls if k == "list" and any(
        svc.path_of.get(p, "").endswith("Flight 1") for p in re.findall(r"'([^']+)' in parents", kw["q"]))]
    assert len(flight) == 1  # first page only: 450 photos would take 5 pages


def test_unavailable_terrain_folder_keeps_the_model(paged):
    svc, con = paged("1. Geological Data Acquisition", acquisition(photos=0, docs=2), deny_list={"6. Drone"})
    res = process(con, ProcessRequest(source_url=URL))
    assert res.ok and res.summary["holes_collar"] == 6 and res.summary["holes_absolute_3d"] == 5  # no DEM
    issues = [i for i in res.discovery["access_issues"] if i.get("path") == "6. Drone"]
    assert issues and issues[0].get("stage") == "D" and issues[0]["final_status"] == "SKIPPED"
    assert res.summary["run_status"] == "PARTIAL_SUCCESS"


def test_drilling_discovery_time_budget_reports_unlisted_folders(paged, monkeypatch):
    budgets = engine.stage_budgets()
    budgets["discover_drillholes"] = {"budget_s": 0, "reserve_s": 0}
    monkeypatch.setattr(engine, "stage_budgets", lambda: budgets)
    svc, con = paged("Project 2026", master(acquisition(photos=0, docs=2)))
    res = process(con, ProcessRequest(source_url=URL))
    # only the linked folder was listed: the folders below it are reported as not listed - never as
    # empty - and the run says which stage stopped (no drillhole data was read)
    unlisted = res.discovery["unlisted_paths"]
    assert "1. Exploration Stage" in unlisted
    assert len([k for k, kw in svc.calls if k == "list"]) == 1
    assert res.status == "FAILED" and res.error_code == "TIME_LIMIT" and "not treated as empty" in res.message
    assert res.diagnostic["category"] == "timeout"


# ----------------------------------------------------------------------------- area-based terrain
def _two_areas():
    far = 30000.0
    c = _collars()
    extra = pd.DataFrame([(f"B{i}", e + far, n, z, "SURVEY_MEASURED")
                          for i, ((e, n), z) in enumerate(list(MEASURED.items())[:3])],
                         columns=list(c.columns))
    files = {"area1/dem.tif": DEM, "area2/dem.tif": geotiff(surface(), x0=X0 + far, nodata=-9999.0)}
    return pd.concat([c, extra], ignore_index=True), files


def test_terrain_windows_are_read_for_the_selected_area_only():
    collars, files = _two_areas()
    crs = {"status": "STATED_IN_SOURCE", "epsg": 32648}
    con, listed = _con(files)
    r0 = build_terrain(con, listed, collars, crs)
    # v5.1 lightweight first: Generate reads the coarse DEM overview around every group, no area in detail
    assert [g["selected"] for g in r0.groups] == [False, False] and r0.status == "READY"
    assert [p for p in r0.patches if not p.get("overview")] == [] and [p["id"] for p in r0.patches] == ["OV"]
    con, listed = _con(files)
    r = build_terrain(con, listed, collars, crs, area_holes=set(r0.groups[0]["holes"]))
    area = [p for p in r.patches if not p.get("overview")]
    assert [g["selected"] for g in r.groups] == [True, False] and len(area) == 1
    assert sorted(area[0].get("holes") or r.groups[0]["holes"]) == sorted(r.groups[0]["holes"])
    assert set(r.groups[1]["holes"]) == {"B0", "B1", "B2"}
    default_bytes = con.range_bytes
    con2, listed2 = _con(files)
    r2 = build_terrain(con2, listed2, collars, crs, area_holes={"B0", "B1", "B2"})
    area2 = [p for p in r2.patches if not p.get("overview")]
    assert [g["selected"] for g in r2.groups] == [False, True] and len(area2) == 1
    assert area2[0]["dem"] == ["dem.tif"] and default_bytes > 0
    # DEM sampling covers the whole project in both cases (collar elevations of every area)
    assert set(r.samples) == set(r2.samples) and {"B0", "B1"} <= set(r.samples)


# ----------------------------------------------------------------------------- stage budgets
def test_slow_dem_stage_keeps_the_model_and_marks_partial(monkeypatch):
    budgets = engine.stage_budgets()
    budgets["terrain_dem"] = {"budget_s": 0, "reserve_s": 0}
    monkeypatch.setattr(engine, "stage_budgets", lambda: budgets)
    res = process(Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2)), req())
    assert res.ok and res.payload_gz and res.summary["holes_in_3d"] >= 6
    assert "E" in res.summary["incomplete_stages"] and res.summary["run_status"] == "PARTIAL_SUCCESS"
    rep = {s["key"]: s["status"] for s in res.diagnostic["stages"]}
    assert rep["E"] == "PARTIAL_TIME_BUDGET" and rep["B"] == rep["C"] == "DONE"


def test_read_stage_budget_preserves_partial_results(monkeypatch):
    calls = {"n": 0}
    real = StageClock.expired

    def expired(self):
        if self.stage == "read_tables":
            calls["n"] += 1
            return calls["n"] > 3  # three files read, then the budget is reached
        return real(self)
    monkeypatch.setattr(StageClock, "expired", expired)
    res = process(Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2)), req())
    assert res.summary["files_not_read_time_budget"] > 0 and "B" in res.summary["incomplete_stages"]
    not_read = [r for r in res.discovery["files"] if r.get("status") == "NOT_READ_TIME_BUDGET"] \
        if "files" in res.discovery else []
    assert res.summary["run_status"] in ("PARTIAL_SUCCESS", "FAILED") or not_read
    if res.ok:
        assert res.summary["run_status"] == "PARTIAL_SUCCESS"


def test_collar_tables_are_read_first():
    con = Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2))
    process(con, req())
    assert "COLLAR" in con.fetched[0].upper()


def test_no_time_for_terrain_skips_it_and_keeps_the_model(monkeypatch):
    monkeypatch.setattr(StageClock, "can_start_terrain", lambda self: False)
    res = process(Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2)), req(), retain=True)
    assert res.ok and res.summary["terrain_status"] == "NOT_STARTED"
    rep = {s["key"]: s["status"] for s in res.diagnostic["stages"]}
    assert all(rep[k] == "SKIPPED_TIME_BUDGET" for k in "DEFG"), rep
    steps = {x["key"]: x["state"] for x in res.discovery["steps"]}
    assert steps["dem"] == steps["ortho"] == "pending"  # not searched: never reported as "not found"
    assert res.summary["run_status"] == "PARTIAL_SUCCESS" and res.retained


# ----------------------------------------------------------------------------- retry without re-import
def test_retry_terrain_without_reading_the_drillhole_files_again(monkeypatch):
    con = Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2))
    monkeypatch.setattr(StageClock, "can_start_terrain", lambda self: False)
    first = process(con, req(), retain=True)
    assert first.summary["terrain_status"] == "NOT_STARTED" and first.retained
    monkeypatch.undo()
    fetched = list(con.fetched)
    res = terrain_update(con, first.retained)
    assert res.ok and con.fetched == fetched  # no drillhole file read again
    assert res.summary["terrain_status"] == "READY"
    assert res.summary["holes_absolute_3d"] == 6 and res.summary["collars_dem_derived"] == 1
    assert counts(res)["readings_total"] == counts(first)["readings_total"]
    assert counts(res)["readings_valid"] > counts(first)["readings_valid"]  # the DEM-derived collar adds its hole
    assert res.retained and res.retained["size"] < 8 * 1024 * 1024
    rep = {s["key"]: s for s in res.diagnostic["stages"]}
    assert rep["B"]["downloads"] == 0 and rep["B"]["requests"] == 0  # model rebuilt from session memory


def test_terrain_retry_context_round_trip_is_exact():
    frame = pd.DataFrame({"Hole_ID": ["A", "B", None, "A"], "Depth": [1.0, None, 3.5, 4.0],
                          "Flag": [True, False, True, True], "N": [1, 2, 3, 4]})
    out = engine._unpack_frame(engine._pack_frame(frame))
    pd.testing.assert_frame_equal(out, frame)


# ----------------------------------------------------------------------------- server: /api/terrain, memory limits
def test_server_terrain_retry_flow(start, monkeypatch):  # noqa: F811
    con = Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2))
    srv, base = start(DEMO, connector_factory=lambda s: con)
    b = Browser(base)
    b.json("/api/session")
    code, r = b.post("/api/terrain", {})
    assert code == 409 and r["error_code"] == "NOTHING_LOADED"
    monkeypatch.setattr(StageClock, "can_start_terrain", lambda self: False)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["model"]["summary"]["terrain_status"] == "NOT_STARTED"
    assert r["model"]["terrain_retry"]
    monkeypatch.undo()
    n = len(con.fetched)
    code, r = b.post("/api/terrain", {})
    assert code == 200 and r["ok"] and r["model"]["summary"]["terrain_status"] == "READY"
    assert len(con.fetched) == n
    for s in list(srv.app.contexts.values()):  # context dropped (server limit / restart)
        srv.app.keep_context(s, None)
    code, r = b.post("/api/terrain", {})
    assert code == 409 and r["error_code"] == "NO_TERRAIN_CONTEXT"


def test_terrain_contexts_are_limited_per_server(start):  # noqa: F811
    srv, _ = start(DEMO)
    app = srv.app
    app.cfg.max_terrain_contexts = 2
    sessions = [Session(sid=f"s{i}", created=0.0, last_seen=0.0) for i in range(3)]
    for s in sessions:
        app.keep_context(s, {"size": 1})
    assert sessions[0].terrain_ctx is None and sessions[1].terrain_ctx and sessions[2].terrain_ctx
    assert list(app.contexts) == ["s1", "s2"]
    app.keep_context(sessions[1], None)
    assert list(app.contexts) == ["s2"]


def test_retained_context_too_large_is_not_kept(monkeypatch):
    import ngm3d.config as cfg
    real = cfg.system()
    patched = {**real, "server": {**real.get("server", {}), "terrain_context_max_mb": 0}}
    monkeypatch.setattr(engine.config, "system", lambda: patched)
    res = process(Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2)), req(), retain=True)
    assert res.ok and res.retained is None


# ----------------------------------------------------------------------------- zero persistence
def test_targeted_run_and_terrain_retry_write_nothing(tmp_path, monkeypatch):
    import tempfile
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    monkeypatch.chdir(work)
    con = Mem("1. Geological Data Acquisition", acquisition(photos=5, docs=2))
    t = time.time()
    res = process(con, req(), retain=True)
    terrain_update(con, res.retained)
    assert list(tmp.iterdir()) == [] and list(work.iterdir()) == []
    assert time.time() - t < 120
