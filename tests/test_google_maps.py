"""v4.9: Google Maps in the browser - configuration, the page's security headers, the map payload, the
user's consent to show the project location, and the page's error reports.

No Google service is called: the server never contacts Google Maps (the browser does), and every key here
is a placeholder. Everything is SYNTHETIC."""

from __future__ import annotations

import logging
import re

import pytest

from ngm3d.dashboard.server import STATIC_DIR
from tests.fixtures import synthetic as syn
from tests.test_server import DEMO, OAUTH_ENV, Browser, start  # noqa: F401

KEY = "placeholder-browser-key-for-tests"
# v5.0: the map is optional and off by default - these tests switch it on explicitly with a placeholder key
MAPS = {**DEMO, "NGM_GOOGLE_MAPS_API_KEY": KEY, "NGM_GOOGLE_MAPS_ENABLED": "1"}


@pytest.fixture(autouse=True)
def _raster_free(monkeypatch):
    monkeypatch.setenv("NGM_LEGACY_RASTER_TERRAIN", "0")


def _loaded(start, env=MAPS):  # noqa: F811
    srv, base = start(env)
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"]
    return srv, b


# ----------------------------------------------------------------------------- configuration and headers
def test_missing_key_means_not_configured_and_strict_page(start):  # noqa: F811
    _, base = start(DEMO)
    b = Browser(base)
    code, cfg = b.json("/api/maps-config")
    assert code == 200 and cfg["configured"] is False and cfg["key"] is None
    code, hdrs, html = b.req("/")
    assert code == 200 and hdrs["Referrer-Policy"] == "no-referrer"
    assert "maps.googleapis.com" not in hdrs["Content-Security-Policy"] and b"nonce=" not in html
    assert Browser(base).json("/healthz")[1]["maps"] == {"configured": False, "enabled": False, "map_id": False}


def test_v5_map_is_off_by_default_even_with_a_key(start):  # noqa: F811
    """v5.0: Google Maps is never required - a key alone does not switch the map on (NGM_GOOGLE_MAPS_ENABLED)."""
    _, base = start({**DEMO, "NGM_GOOGLE_MAPS_API_KEY": KEY})
    b = Browser(base)
    code, cfg = b.json("/api/maps-config")
    assert code == 200 and cfg["configured"] is False and cfg["key"] is None
    code, hdrs, html = b.req("/")
    assert "maps.googleapis.com" not in hdrs["Content-Security-Policy"] and hdrs["Referrer-Policy"] == "no-referrer"
    assert KEY.encode() not in html and KEY.encode() not in b.req("/healthz")[2]


def test_key_is_served_to_the_page_only_with_a_nonce_csp(start):  # noqa: F811
    _, base = start({**MAPS, "NGM_GOOGLE_MAPS_MAP_ID": "placeholder-map-id"})
    b = Browser(base)
    code, cfg = b.json("/api/maps-config")
    assert code == 200 and cfg["configured"] and cfg["key"] == KEY and cfg["map_id"] == "placeholder-map-id"
    assert cfg["consent"] is False and cfg["legacy_raster_terrain"] is False
    code, hdrs, html = b.req("/")
    csp = hdrs["Content-Security-Policy"]
    nonce = re.search(r"'nonce-([A-Za-z0-9_-]+)'", csp).group(1)
    tags = re.findall(rb"<script[^>]*>", html)
    assert tags and all(f'nonce="{nonce}"'.encode() in t for t in tags)  # every own script, nothing else
    assert "'strict-dynamic'" in csp and "https://*.googleapis.com" in csp and "frame-ancestors 'none'" in csp
    assert hdrs["Referrer-Policy"] == "strict-origin-when-cross-origin"  # origin only, never the path
    assert Browser(base).req("/")[1]["Content-Security-Policy"] != csp  # a new nonce per response
    raw = Browser(base).req("/healthz")[2]
    assert KEY.encode() not in raw  # health is public: never the key
    assert b'"configured": true' in raw or b'"configured":true' in raw
    assert KEY.encode() not in b.req("/api/session")[2]


def test_key_never_reaches_an_unauthenticated_browser(start):  # noqa: F811
    _, base = start({**OAUTH_ENV, "NGM_GOOGLE_MAPS_API_KEY": KEY, "NGM_GOOGLE_MAPS_ENABLED": "1"})
    b = Browser(base)
    code, _, raw = b.req("/api/maps-config")
    assert code == 401 and KEY.encode() not in raw
    assert KEY.encode() not in b.req("/")[2] and KEY.encode() not in b.req("/healthz")[2]


# ----------------------------------------------------------------------------- map payload and consent
def test_map_payload_has_positions_only_and_needs_consent(start):  # noqa: F811
    srv, b = _loaded(start)
    code, m = b.json("/api/map")
    assert code == 200 and m["status"] == "OK" and m["consent"] is False and m["crs"]["epsg"] == 32648
    assert len(m["holes"]) == len(syn.ALPHA_HOLES) and m["traces"] and m["bounds"]
    for h in m["holes"]:
        assert set(h) == {"id", "lat", "lon", "z", "mode", "z_status", "in_crs_area"}  # no pXRF value
    assert {h["id"]: h["z_status"] for h in m["holes"]}["FXDH2604"] == "UNKNOWN"  # no RL: never invented
    code, r = b.post("/api/map-consent", {"given": True})
    assert code == 200 and r["consent"] is True
    assert b.json("/api/map")[1]["consent"] is True and b.json("/api/maps-config")[1]["consent"] is True
    code, r = b.post("/api/process", {"source_url": syn.BETA_URL})  # another project asks again
    assert code == 200 and b.json("/api/map")[1]["consent"] is False
    code, r = b.post("/api/clear", {})
    assert b.json("/api/map")[0] == 404


def test_consent_needs_a_model_and_is_per_session(start):  # noqa: F811
    srv, base = start(MAPS)
    b = Browser(base)
    code, r = b.post("/api/map-consent", {"given": True})
    assert code == 409 and r["error_code"] == "NOTHING_LOADED"
    assert b.json("/api/map")[0] == 404
    b.post("/api/process", {"source_url": syn.ALPHA_URL})
    b.post("/api/map-consent", {"given": True})
    other = Browser(base)  # another browser session: its own consent
    other.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert other.json("/api/map")[1]["consent"] is False and b.json("/api/map")[1]["consent"] is True


def test_map_changes_do_not_rebuild_the_model(start):  # noqa: F811
    srv, b = _loaded(start)
    v = b.json("/api/session")[1]["model"]["model_version"]
    for _ in range(3):  # map type / camera / zoom are browser-only; the payload is served from memory
        assert b.json("/api/map")[0] == 200
    assert b.json("/api/session")[1]["model"]["model_version"] == v


# ----------------------------------------------------------------------------- page error reports
def test_client_errors_are_logged_as_codes_only(start, caplog):  # noqa: F811
    srv, b = _loaded(start)
    caplog.set_level(logging.WARNING, logger="ngm3d.dashboard.server")
    code, r = b.post("/api/client-error", {"stage": "render_viewport", "kind": "model_load", "endpoint": "model",
                                           "http_status": 200, "exception": "RangeError", "code": "PAYLOAD_SHAPE"})
    assert code == 200 and re.fullmatch(r"[0-9a-f]{8}", r["diagnostic_id"])
    line = [rec.getMessage() for rec in caplog.records if "client error" in rec.getMessage()][-1]
    assert f"diag={r['diagnostic_id']}" in line and "stage=render_viewport" in line and "exception=RangeError" in line
    caplog.clear()
    b.post("/api/client-error", {"stage": "FXDH2601 Cu 1234 ppm", "endpoint": "https://drive.google.com/x?id=1",
                                 "exception": "TypeError: hole FXDH2601", "code": syn.ALPHA_FOLDER_ID + "/x"})
    line = [rec.getMessage() for rec in caplog.records if "client error" in rec.getMessage()][-1]
    assert "FXDH" not in line and "drive.google" not in line and syn.ALPHA_FOLDER_ID not in line
    assert line.count("=invalid") == 4
    for _ in range(60):
        code, _ = b.post("/api/client-error", {"stage": "map"})
    assert code == 429  # bounded per session


# ----------------------------------------------------------------------------- the page itself
def _static(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_page_loads_only_the_official_maps_javascript_api():
    js = _static("app.js")
    hosts = set(re.findall(r"https://([a-z0-9.-]+\.(?:google|googleapis|gstatic)\.com)", js))
    assert hosts - {"drive.google.com"} == {"maps.googleapis.com"}, hosts  # Drive: the source link form only
    assert "maps/api/js?" in js and "loading: \"async\"" in js and "gm_authFailure" in js
    assert "auth_referrer_policy" in js
    for banned in ("khms", "mt0.google", "mt1.google", "tile.googleapis.com", "/vt?", "createTiles", "toDataURL",
                   "getImageData", "3dtiles", "root.json"):
        assert banned not in js, banned  # no tile requests, no imagery or mesh extraction
    assert 'name="referrer"' not in _static("index.html")  # header-controlled (origin only with a key)


def test_page_never_hides_google_attribution():
    css = _static("app.css")
    for sel in ("gm-style-cc", "gmnoprint", "gm-style", "gm-bundled-control", "gmnoscreen"):
        assert sel not in css, sel


def test_google_elevations_stay_in_the_page():
    js = _static("app.js")
    # results live in G.elev only: never posted to the server, never stored, never in the 3D model
    for m in re.finditer(r"apiPost\(([^)]*)\)", js):
        assert "elev" not in m.group(1).lower(), m.group(0)
    assert "G.elev" not in js[js.index("function renderViewport"):js.index("function renderViewport") + 4000]
    for m in re.finditer(r"localStorage\.setItem\(([^)]*)\)", js):
        assert "elev" not in m.group(1).lower()


def test_google_3d_receives_no_drillhole_names_and_stays_on_the_surface():
    js = _static("app.js")
    body = js[js.index("function draw3DLayers"):js.index("function mapUpdate")]
    assert "r.id" not in body.replace("(G.data.traces || {})[r.id]", "")  # names stay in the page's own card
    assert body.count('altitudeMode: "CLAMP_TO_GROUND"') == 2  # surface overlays only - never underground
    assert "RELATIVE_TO_MESH" not in js and "ABSOLUTE" not in body
