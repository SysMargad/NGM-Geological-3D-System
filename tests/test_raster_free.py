"""v4.9: the default workflow reads no project DEM / orthophoto. One Drive link -> drillhole + pXRF model;
the geographical view is Google Maps in the browser. Also the production defect of v4.8: a collar CRS
confirmed after the early check was kept by the session but the model showed CRS UNKNOWN.

Everything is SYNTHETIC and in memory (no real Drive, no Google call, no raster file on disk)."""

from __future__ import annotations

import threading

import pytest

from ngm3d import config
from ngm3d.connectors import InMemoryConnector
from ngm3d.dashboard.demo import MultiFolderConnector
from ngm3d.engine import ProcessRequest, process
from tests.fixtures import synthetic as syn
from tests.test_server import DEMO, Browser, SlowConnector, start  # noqa: F401

REPO_ID = "1FixtureDemRepository000000000"
REPO_URL = f"https://drive.google.com/drive/folders/{REPO_ID}"
RASTER = b"II*\x00" + b"\x00" * 64  # a TIFF signature: never opened in v4.9, so its content does not matter


def _without_crs() -> dict[str, bytes]:
    files = syn.alpha_files()
    collar = [["SYNTHETIC FIXTURE - not real data"], [], ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    collar += [[h, *v] for h, v in syn.ALPHA_HOLES.items()]
    files["FXA_COLLAR.xlsx"] = syn.xlsx({"Collar": collar})
    return files


class Recorder:
    """Connector factory that records every resolve / listing / read per folder."""

    def __init__(self, files=None):
        self.files = files if files is not None else {**syn.alpha_files(), "Drone/Fixture_DEM_5m.tif": RASTER,
                                                      "Drone/Fixture_Ortho.tif": RASTER}
        self.log: list[tuple[str, str]] = []
        self.created = 0

    def connector(self):
        log = self.log

        class Rec(InMemoryConnector):
            def resolve(self, url):
                log.append(("resolve", self.folder_id))
                return super().resolve(url)

            def fetch(self, sf):
                log.append(("fetch", sf.name))
                return super().fetch(sf)

            def fetch_range(self, sf, start, end):
                log.append(("range", sf.name))
                return super().fetch_range(sf, start, end)

        return MultiFolderConnector({
            syn.ALPHA_FOLDER_ID: Rec(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, self.files),
            REPO_ID: Rec(REPO_ID, "Central DEM Repository", {"Fixture_Alpha_DEM_5m.tif": RASTER})})

    def __call__(self, session):
        self.created += 1
        return self.connector()

    def rasters_read(self) -> list[str]:
        return [n for k, n in self.log if k in ("fetch", "range") and n.lower().endswith((".tif", ".tiff", ".ecw"))]

    def tables_read(self) -> int:
        return sum(1 for k, n in self.log if k == "fetch" and n.lower().endswith((".xlsx", ".csv", ".xls")))


@pytest.fixture
def raster_free(monkeypatch):
    monkeypatch.setenv("NGM_LEGACY_RASTER_TERRAIN", "0")  # the production default (config/system.yaml)
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)  # configured but ignored by the default workflow


def test_raster_terrain_switch(monkeypatch):
    """v5.0: project DEM / orthophoto are read by default again; the v4.9 raster-free mode stays available."""
    monkeypatch.delenv("NGM_LEGACY_RASTER_TERRAIN", raising=False)
    monkeypatch.delenv("NGM_RASTER_TERRAIN", raising=False)
    assert config.raster_terrain() is True  # config/system.yaml terrain.raster_enabled: true
    monkeypatch.setenv("NGM_RASTER_TERRAIN", "0")
    assert config.raster_terrain() is False
    monkeypatch.delenv("NGM_RASTER_TERRAIN")
    monkeypatch.setenv("NGM_LEGACY_RASTER_TERRAIN", "off")  # the v4.9 variable name is still honoured
    assert config.raster_terrain() is False and config.legacy_raster_terrain() is False


def test_import_reads_no_dem_or_orthophoto_and_scans_no_repository(raster_free):
    rec = Recorder()
    res = process(rec.connector(), ProcessRequest(source_url=syn.ALPHA_URL))
    assert res.ok and res.summary["holes_collar"] == len(syn.ALPHA_HOLES)
    assert rec.rasters_read() == []  # neither the project's rasters nor the repository's
    assert ("resolve", REPO_ID) not in rec.log  # the DEM repository is never opened
    assert res.summary["terrain_status"] == "DISABLED" and res.terrain_report["status"] == "DISABLED"
    assert not res.summary.get("terrain_patches")
    geo = res.geo_context
    assert geo["crs"]["epsg"] == 32648 and len(geo["holes"]) == len(syn.ALPHA_HOLES) and geo["traces"]
    steps = {s["key"]: s for s in res.discovery["steps"]}
    assert "dem" not in steps and "ortho" not in steps and "terrain" not in steps  # never shown as "missing"
    assert steps["map"]["state"] == "done"
    assert all(len(pts) <= config.maps_settings({})["trace_points_per_hole"] for pts in geo["traces"].values())


def test_unknown_collar_crs_is_a_warning_not_a_guess(raster_free):
    rec = Recorder(files=_without_crs())
    res = process(rec.connector(), ProcessRequest(source_url=syn.ALPHA_URL))
    assert res.ok and res.geo_context["crs"]["epsg"] is None  # never invented
    steps = {s["key"]: s for s in res.discovery["steps"]}
    assert steps["map"]["state"] == "warning"


@pytest.mark.parametrize("when", ["after_early_check", "normalise"])
def test_crs_confirmed_after_the_early_check_reaches_the_model(raster_free, when):
    """The v4.8 production defect: EPSG:32649 accepted after the early check, kept by the session - and the
    model showed CRS UNKNOWN. v4.8 applied a CRS confirmed during normalisation only at the terrain stage;
    without terrain candidates (always, from v4.9) it was never applied ("normalise" fails on v4.8 code)."""
    rec = Recorder(files=_without_crs())
    confirmed: dict = {}
    early: list[dict] = []
    epsg = {"epsg": 32648, "text": "EPSG:32648", "confirmed_by": "tester@example.org"}

    def on_early(info):
        early.append(dict(confirmed))
        if when == "after_early_check":  # the user answers the early question while pXRF is read
            confirmed.update(epsg)

    def progress(stage, *_):
        if stage == when:  # the user confirms while the tables are normalised
            confirmed.update(epsg)

    res = process(rec.connector(), ProcessRequest(source_url=syn.ALPHA_URL), progress=progress, on_early=on_early,
                  crs_provider=lambda: dict(confirmed) if confirmed else None)
    assert early and early[0] == {}  # nothing was confirmed at the early check
    crs = res.geo_context["crs"]
    assert crs["epsg"] == 32648 and crs["status"] == "CONFIRMED_BY_USER"
    assert res.terrain_report["status"] == "DISABLED"


# ----------------------------------------------------------------------------- dashboard
def test_crs_confirmation_rebuilds_the_model_without_drive(start, raster_free):  # noqa: F811
    rec = Recorder(files=_without_crs())
    srv, base = start(DEMO, connector_factory=rec)
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"] and r["model"]["crs"]["epsg"] is None
    assert r["model"]["summary"]["terrain_status"] == "DISABLED"
    tables, created = rec.tables_read(), rec.created
    code, m = b.json("/api/map")
    assert code == 200 and m["status"] == "CRS_UNKNOWN" and m["holes"] == []
    code, r = b.post("/api/crs", {"crs_epsg": 32648})
    assert code == 200 and r["ok"], r
    assert r["model"]["crs"] == {"status": "CONFIRMED_BY_USER", "epsg": 32648, "text": "EPSG:32648"}
    assert rec.created == created and rec.tables_read() == tables  # no Drive connector, nothing re-read
    assert rec.rasters_read() == []
    code, m = b.json("/api/map")
    assert code == 200 and m["status"] == "OK" and len(m["holes"]) == len(syn.ALPHA_HOLES)
    assert srv.app.store.get(b.cookie).request["mapping"]["crs"]["epsg"] == 32648  # later operations keep it
    code, r = b.post("/api/crs", {"crs_epsg": 32649})  # corrected by the user: applied again, never mixed
    assert code == 200 and r["model"]["crs"]["epsg"] == 32649
    assert b.json("/api/map")[1]["crs"]["epsg"] == 32649


def test_terrain_endpoint_is_disabled_but_never_destroys_the_model(start, raster_free):  # noqa: F811
    rec = Recorder()
    _, base = start(DEMO, connector_factory=rec)
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    code, r = b.post("/api/terrain", {})
    assert code == 409 and r["error_code"] == "LEGACY_TERRAIN_DISABLED"
    assert b.req("/api/model")[0] == 200 and rec.rasters_read() == []
    s = b.json("/api/session")[1]
    assert s["early"] is None or s["early"]["repository"]["configured"] == 0


def test_crs_sent_during_a_running_import_is_applied_to_it(start, raster_free):  # noqa: F811
    slow = SlowConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, _without_crs())
    srv, base = start(DEMO, connector_factory=lambda s: slow)
    b = Browser(base)
    b.json("/api/session")
    out = {}
    th = threading.Thread(target=lambda: out.update(r=b.post("/api/process", {"source_url": syn.ALPHA_URL})))
    th.start()
    assert slow.entered.wait(10)
    code, r = b.post("/api/crs", {"crs_epsg": 32648})
    assert code == 200 and r["applied"] == "PENDING_IN_RUNNING_IMPORT"
    slow.gate.set()
    th.join(60)
    code, r = out["r"]
    assert code == 200 and r["model"]["crs"]["status"] == "CONFIRMED_BY_USER" and "crs_pending" not in r
    sess = srv.app.store.get(b.cookie)
    assert sess.pending_crs is None and sess.model.geo_context["crs"]["epsg"] == 32648


def test_crs_confirmed_while_the_model_is_built_is_returned_as_pending(start, raster_free, monkeypatch):  # noqa: F811
    """A CRS that arrives after the last point where the import can use it is never silently dropped: the
    response names it (crs_pending) and the page applies it with a rebuild from session memory."""
    import ngm3d.engine as engine

    rec = Recorder(files=_without_crs())
    srv, base = start(DEMO, connector_factory=rec)
    b = Browser(base)
    b.json("/api/session")
    orig, sent = engine._finish, []

    def finish(*a, **k):  # the user confirms while the model is being built
        if not sent:
            sent.append(b.post("/api/crs", {"crs_epsg": 32649}))
        return orig(*a, **k)
    monkeypatch.setattr(engine, "_finish", finish)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert sent[0][0] == 200 and sent[0][1]["applied"] == "PENDING_IN_RUNNING_IMPORT"
    assert code == 200 and r["model"]["crs"]["epsg"] is None
    assert r["crs_pending"] == {"epsg": 32649, "rebuild": True}
    created = rec.created
    code, r = b.post("/api/crs", {"crs_epsg": r["crs_pending"]["epsg"]})  # what the page does next
    assert code == 200 and r["model"]["crs"]["epsg"] == 32649 and rec.created == created
    assert srv.app.store.get(b.cookie).pending_crs is None


def test_health_reports_raster_free_mode(start, raster_free):  # noqa: F811
    _, base = start(DEMO)
    code, h = Browser(base).json("/healthz")
    assert code == 200 and h["legacy_raster_terrain"] is False
