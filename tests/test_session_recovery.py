"""v4.7: session lifetime, Google token renewal, same-account recovery, server restarts, DEM-first CRS
confirmation and terrain steps without re-reading the drilling files.

Everything is SYNTHETIC and in memory; Google endpoints are faked (no real token, no real Drive)."""

from __future__ import annotations

import threading
import time
import urllib.parse

import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.dashboard.auth import DRIVE_READONLY, GoogleOAuth
from ngm3d.dashboard.demo import MultiFolderConnector
from ngm3d.dashboard.sessions import SessionStore
from ngm3d.engine import ProcessRequest, process
from tests.fixtures import synthetic as syn
from tests.test_server import (CLIENT_ID, DEMO, OAUTH_ENV, TOKEN, Browser, FakeGoogle, SlowConnector,  # noqa: F401
                               _id_token, start)

rasterio = pytest.importorskip("rasterio")
from tests.test_dem_repository import REPO_ID, REPO_URL, _alpha_without_crs  # noqa: E402
from tests.test_terrain_audit import DRONE, geotiff, surface  # noqa: E402

DEM = geotiff(surface(), nodata=-9999.0)
NEW_TOKEN = "renewed-access-token-value"
REFRESH = "test-refresh-token-value"


class RenewingGoogle(FakeGoogle):
    """Fake Google that issues a refresh token at sign-in and renews access tokens with it."""

    def __init__(self, *a, renew_ok=True, issue_refresh=True, **k):
        super().__init__(*a, **k)
        self.renew_ok, self.issue_refresh = renew_ok, issue_refresh

    def __call__(self, method, url, data, headers):
        if url == GoogleOAuth.TOKEN_URL and (data or {}).get("grant_type") == "refresh_token":
            self.calls.append((method, url, dict(data or {}), dict(headers or {})))
            assert data["refresh_token"] == REFRESH
            if not self.renew_ok:
                return 400, {"error": "invalid_grant"}
            return 200, {"access_token": NEW_TOKEN, "expires_in": 3599, "scope": f"openid email {DRIVE_READONLY}"}
        if url == GoogleOAuth.USERINFO_URL:
            self.calls.append((method, url, dict(data or {}), dict(headers or {})))
            return 200, {"email": self.email, "email_verified": True}
        status, body = super().__call__(method, url, data, headers)
        if url == GoogleOAuth.TOKEN_URL and status == 200 and self.issue_refresh:
            body = {**body, "refresh_token": REFRESH}
        return status, body

    def renewals(self) -> int:
        return sum(1 for _, u, d, _ in self.calls if u == GoogleOAuth.TOKEN_URL and d.get("grant_type") == "refresh_token")


class Factory:
    """Connector factory recording which tables / rasters each run fetched (to prove what is NOT re-read)."""

    def __init__(self, files=None, repo=None):
        self.files = files if files is not None else syn.alpha_files()
        self.repo = repo
        self.fetched: list[str] = []
        self.tokens: list[str | None] = []

    def __call__(self, session):
        self.tokens.append((session.auth or {}).get("access_token"))
        fetched = self.fetched

        class Rec(InMemoryConnector):
            def fetch(self, sf):
                fetched.append(sf.name)
                return super().fetch(sf)

        folders = {syn.ALPHA_FOLDER_ID: Rec(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, self.files)}
        if self.repo is not None:
            folders[REPO_ID] = Rec(REPO_ID, "Central DEM Repository", self.repo)
        return MultiFolderConnector(folders)

    def tables_read(self) -> int:
        return sum(1 for n in self.fetched if n.lower().endswith((".xlsx", ".csv", ".xls")))


def sign_in(b: Browser, google: FakeGoogle) -> str:
    code, hdrs, _ = b.req("/auth/login")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(hdrs["Location"]).query))
    google.nonce = q["nonce"]
    code, hdrs, _ = b.req("/auth/callback?" + urllib.parse.urlencode({"state": q["state"], "code": "c"}))
    assert code == 302
    return hdrs["Location"]


@pytest.fixture
def oauth_srv(start):  # noqa: F811
    def make(google, factory=None, env=None, store=None):
        factory = factory or Factory()
        srv, base = start({**OAUTH_ENV, **(env or {})}, connector_factory=factory, oauth_http=google, store=store)
        return srv, base, factory
    return make


# ----------------------------------------------------------------------------- session lifetime
def test_policy_defaults_and_env_overrides(start):  # noqa: F811
    srv, _ = start(DEMO)
    assert srv.app.cfg.idle_seconds == 120 * 60 and srv.app.cfg.max_age_seconds == 8 * 3600
    assert srv.app.cfg.warn_seconds == 600
    srv2, _ = start({**DEMO, "NGM_SESSION_IDLE_MINUTES": "45", "NGM_SESSION_MAX_HOURS": "2",
                     "NGM_SESSION_WARN_MINUTES": "5"})
    assert (srv2.app.cfg.idle_seconds, srv2.app.cfg.max_age_seconds, srv2.app.cfg.warn_seconds) == (2700, 7200, 300)


def test_long_running_job_outlives_the_idle_timeout():
    now = [0.0]
    store = SessionStore(idle_seconds=1800, max_age_seconds=8 * 3600, clock=lambda: now[0])
    s = store.create()
    s.user = "u@example.org"
    s.busy.acquire()  # a job runs (e.g. a 20-minute import followed by Continue processing)
    now[0] += 3 * 3600  # far beyond the idle timeout, nobody touches the page
    assert store.sweep() == 0 and store.get(s.sid, touch=False) is s  # a running job keeps its session
    s.busy.release()
    store.touch(s)  # the job end counts as activity
    now[0] += 1700
    assert store.get(s.sid, touch=False) is s
    now[0] += 200
    assert store.get(s.sid) is None
    assert store.end_reason(s.sid) == {"reason": "IDLE_TIMEOUT", "ended_s_ago": 0}


def test_heartbeat_does_not_renew_but_activity_does(start):  # noqa: F811
    now = [1000.0]
    store = SessionStore(idle_seconds=7200, max_age_seconds=8 * 3600, clock=lambda: now[0])
    srv, base = start(DEMO, store=store)
    b = Browser(base)
    b.json("/api/session")
    now[0] += 7000
    code, h = b.json("/api/heartbeat")
    assert code == 200 and h["alive"] and h["timing"]["idle_s"] == 200 and h["timing"]["warn"]
    assert h["timing"]["ends_by"] == "IDLE_TIMEOUT" and h["server"]["boot_id"] == srv.app.boot_id
    code, r = b.post("/api/activity")
    assert code == 200 and r["timing"]["idle_s"] == 7200 and not r["timing"]["warn"]
    now[0] += 7201  # heartbeats alone never keep an inactive session
    for _ in range(3):
        b.json("/api/heartbeat")
    code, h = b.json("/api/heartbeat")
    assert not h["alive"] and h["session_lost"]["reason"] == "IDLE_TIMEOUT"


def test_maximum_lifetime_warning_and_end(start):  # noqa: F811
    now = [0.0]
    store = SessionStore(idle_seconds=7200, max_age_seconds=8 * 3600, clock=lambda: now[0])
    _, base = start(DEMO, store=store)
    b = Browser(base)
    b.json("/api/session")
    for _ in range(16):  # active every 29 minutes
        now[0] += 29 * 60
        b.post("/api/activity")
    now[0] += 11 * 60  # 16 x 29 min + 11 min = 7 h 55 min after the session started
    t = b.json("/api/session")[1]["timing"]
    assert t["ends_by"] == "MAX_LIFETIME" and t["warn"] and t["expires_in_s"] == 300
    now[0] += 301
    s = b.json("/api/session")[1]
    assert s["session_lost"]["reason"] == "MAX_LIFETIME" and s["model"] is None


# ----------------------------------------------------------------------------- Google token
def test_access_token_is_renewed_during_processing(oauth_srv):
    google = RenewingGoogle()
    srv, base, factory = oauth_srv(google)
    b = Browser(base)
    sign_in(b, google)
    sess = srv.app.store.get(b.cookie)
    assert sess.auth["refresh_token"] == REFRESH  # server memory only
    raw = b.req("/api/session")[2]
    assert REFRESH.encode() not in raw and TOKEN.encode() not in raw
    assert b.json("/api/session")[1]["timing"]["google"]["renewable"] is True
    sess.auth["expires_at"] = time.time() - 5  # the 1-hour token expired during a long session
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"] and google.renewals() == 1
    assert factory.tokens[-1] == NEW_TOKEN and sess.auth["refresh_token"] == REFRESH


def test_connector_renews_its_token_in_the_middle_of_a_run():
    pytest.importorskip("googleapiclient")
    from google.auth.exceptions import RefreshError

    from ngm3d.connectors.drive_errors import classify
    from ngm3d.connectors.gdrive import GoogleDriveConnector

    calls = []
    con = GoogleDriveConnector.from_access_token("old", "u@example.org", expires_at=time.time() - 1,
                                                 renew=lambda: (calls.append(1) or ("fresh", time.time() + 3600)))
    creds = con.service._http.credentials
    assert creds.expired  # google-auth refreshes before the next Drive request
    creds.refresh(None)
    assert creds.token == "fresh" and calls == [1]

    def fail():
        raise RuntimeError("no refresh token")
    bad = GoogleDriveConnector.from_access_token("old", "u@example.org", expires_at=time.time() - 1, renew=fail)
    with pytest.raises(RefreshError) as ei:
        bad.service._http.credentials.refresh(None)
    assert classify(ei.value).code == "AUTH_EXPIRED"  # reported as an expired sign-in, never retried


# ----------------------------------------------------------------------------- re-authentication
def test_same_account_recovers_model_and_resumes_the_terrain_step(oauth_srv):
    google = RenewingGoogle(issue_refresh=False)  # no refresh token: the user must sign in again
    factory = Factory(files={**syn.alpha_files(), f"{DRONE}/dem.tif": DEM})
    srv, base, _ = oauth_srv(google, factory)
    b = Browser(base)
    sign_in(b, google)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"]
    tables = factory.tables_read()
    srv.app.store.get(b.cookie).auth["expires_at"] = time.time() - 1
    code, r = b.post("/api/terrain", {})
    assert code == 401 and r["error_code"] == "AUTH_EXPIRED" and "kept" in r["message"]
    assert b.req("/api/model")[0] == 200  # the model is not deleted because a token expired
    s = b.json("/api/session")[1]
    assert s["authenticated"] and s["resume"]["kind"] == "terrain"
    old_cookie = b.cookie
    assert sign_in(b, google) == "/#recovered"
    assert b.cookie != old_cookie  # rotated at sign-in
    assert b.req("/api/model")[0] == 200
    code, r = b.post("/api/resume", {})
    assert code == 200 and r["ok"] and r["model"]["summary"]["terrain_status"] == "READY"
    assert factory.tables_read() == tables  # no drilling table read again
    assert b.json("/api/session")[1]["resume"] is None


def test_same_account_recovers_after_losing_the_cookie(oauth_srv):
    google = RenewingGoogle()
    srv, base, _ = oauth_srv(google)
    first = Browser(base)
    sign_in(first, google)
    assert first.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    second = Browser(base)  # browser closed (session cookie gone), or another tab profile
    assert sign_in(second, google) == "/#recovered"
    assert second.req("/api/model")[0] == 200
    assert first.req("/api/model")[0] == 401  # the old cookie no longer opens the session
    assert len(srv.app.store) == 1


def test_another_account_never_recovers_the_previous_users_data(oauth_srv):
    google = RenewingGoogle(email="geologist@example.org")
    srv, base, _ = oauth_srv(google)
    a = Browser(base)
    sign_in(a, google)
    assert a.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    google.email = "colleague@example.org"
    other = Browser(base)  # another account in another browser
    assert sign_in(other, google) == "/"
    assert other.json("/api/session")[1]["model"] is None and other.req("/api/model")[0] == 404
    assert a.req("/api/model")[0] == 200  # the first user's session is untouched
    same_browser = sign_in(a, google)  # another account signs in on the first user's browser
    assert same_browser == "/" and a.req("/api/model")[0] == 404
    assert a.json("/api/session")[1]["user"] == "colleague@example.org"


# ----------------------------------------------------------------------------- sign-out, restart
def test_sign_out_releases_everything_and_revokes(oauth_srv):
    google = RenewingGoogle()
    srv, base, _ = oauth_srv(google)
    b = Browser(base)
    sign_in(b, google)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    sess = srv.app.store.get(b.cookie)
    assert sess.terrain_ctx is not None and list(srv.app.contexts.values()) == [sess]
    cookie = b.cookie
    assert b.post("/api/logout")[0] == 200
    assert len(srv.app.store) == 0 and not srv.app.contexts
    assert sess.model is None and sess.terrain_ctx is None and sess.auth is None and sess.user is None
    assert any(u == GoogleOAuth.REVOKE_URL and d.get("token") == REFRESH for _, u, d, _ in google.calls)
    assert srv.app.store.end_reason(cookie)["reason"] == "SIGNED_OUT"


def test_idle_expiry_revokes_tokens_and_reports_the_reason(oauth_srv):
    now = [0.0]
    google = RenewingGoogle()
    store = SessionStore(idle_seconds=7200, max_age_seconds=8 * 3600, clock=lambda: now[0])
    srv, base, _ = oauth_srv(google, store=store)
    b = Browser(base)
    sign_in(b, google)
    now[0] += 7201
    s = b.json("/api/session")[1]
    assert not s["authenticated"] and s["session_lost"]["reason"] == "IDLE_TIMEOUT"
    for _ in range(50):  # revocation runs in the background (never blocks a request)
        if any(u == GoogleOAuth.REVOKE_URL for _, u, _, _ in google.calls):
            break
        time.sleep(0.05)
    assert any(u == GoogleOAuth.REVOKE_URL and d.get("token") == REFRESH for _, u, d, _ in google.calls)


def test_server_restart_is_reported_and_nothing_is_recovered(start):  # noqa: F811
    _, base1 = start(DEMO)
    b = Browser(base1)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    srv2, base2 = start(DEMO)  # a new process: memory of the old one is gone (zero persistence)
    b.base = base2
    s = b.json("/api/session")[1]
    assert s["model"] is None and s["session_lost"]["reason"] == "UNKNOWN_TO_THIS_SERVER"
    assert s["server"]["boot_id"] == srv2.app.boot_id and s["server"]["uptime_s"] >= 0


# ----------------------------------------------------------------------------- DEM-first CRS
def test_crs_confirmed_while_the_import_runs_is_applied_before_terrain(monkeypatch):
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)
    fetched: list[str] = []
    seen_at_early: list[list[str]] = []

    class Rec(InMemoryConnector):
        def fetch(self, sf):
            fetched.append(sf.name)
            return super().fetch(sf)
    con = MultiFolderConnector({
        syn.ALPHA_FOLDER_ID: Rec(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, _alpha_without_crs("Grid: UTM zone 48")),
        REPO_ID: Rec(REPO_ID, "Central DEM Repository", {"Fixture_Alpha_DEM_5m_EPSG32648.tif": DEM})})
    confirmed: dict = {}

    def on_early(info):
        seen_at_early.append(list(fetched))
        assert info["needs_crs_confirmation"] and info["crs"]["status"] == "PARTIAL"
        assert [d["name"] for d in info["dem_candidates"]] == ["Fixture_Alpha_DEM_5m_EPSG32648.tif"]
        confirmed.update(epsg=32648, text="EPSG:32648", confirmed_by="tester@example.org")  # user enters it now

    res = process(con, ProcessRequest(source_url=syn.ALPHA_URL), on_early=on_early,
                  crs_provider=lambda: dict(confirmed) if confirmed else None)
    assert seen_at_early and all("collar" in n.lower() or "survey" in n.lower() for n in seen_at_early[0])
    assert not any("pxrf" in n.lower() or "vanta" in n.lower() for n in seen_at_early[0])  # before pXRF
    assert res.terrain_report["collar_crs"]["status"] == "CONFIRMED_BY_USER"
    assert res.summary["terrain_status"] == "READY" and res.summary["collars_dem_derived"] == 1


def test_crs_confirmation_and_terrain_retry_never_reimport(start, monkeypatch):  # noqa: F811
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)
    factory = Factory(files=_alpha_without_crs(None), repo={"Fixture_Alpha_DEM_5m.tif": DEM})
    srv, base = start(DEMO, connector_factory=factory)
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["model"]["summary"]["terrain_status"] == "NOT_ALIGNED"
    tables = factory.tables_read()
    early = b.json("/api/session")[1]["early"]
    assert early["needs_crs_confirmation"] and early["repository"]["configured"] == 1
    code, r = b.post("/api/crs", {"crs_epsg": "abc"})
    assert code == 400
    code, r = b.post("/api/crs", {"crs_epsg": 32648})
    assert code == 200 and r["model"]["summary"]["terrain_status"] == "READY"
    assert r["model"]["summary"]["collars_dem_derived"] == 1
    code, r = b.post("/api/terrain", {})  # Retry terrain / Load terrain
    assert code == 200 and r["ok"]
    assert factory.tables_read() == tables  # the drilling tables were read once
    assert srv.app.store.get(b.cookie).request["mapping"]["crs"]["epsg"] == 32648  # kept for this session


def test_crs_sent_during_a_running_import_is_kept_for_it(start):  # noqa: F811
    slow = SlowConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, _alpha_without_crs(None))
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
    assert code == 200
    sess = srv.app.store.get(b.cookie)
    assert sess.request["mapping"]["crs"]["epsg"] == 32648 and sess.pending_crs is None
    assert sess.model.geo_context["crs"]["status"] == "CONFIRMED_BY_USER"


# ----------------------------------------------------------------------------- DEM diagnostics
def test_unconfigured_repository_is_the_stated_reason(start, monkeypatch):  # noqa: F811
    monkeypatch.delenv("NGM_DEM_REPOSITORY_URLS", raising=False)
    res = process(InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files()),
                  ProcessRequest(source_url=syn.ALPHA_URL))
    dd = res.terrain_report["dem_diagnosis"]
    assert dd["checks"][0] == {"check": "repository_configured", "status": "FAILED",
                               "detail": dd["checks"][0]["detail"]} and "NGM_DEM_REPOSITORY_URLS" in dd["reason"]
    _, base = start(DEMO)
    assert Browser(base).json("/healthz")[1]["dem_repositories_configured"] == 0
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)
    assert Browser(base).json("/healthz")[1]["dem_repositories_configured"] == 1


def test_entered_project_name_and_romanisation_variants_find_the_dem(monkeypatch):
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)
    con = MultiFolderConnector({
        syn.ALPHA_FOLDER_ID: InMemoryConnector(syn.ALPHA_FOLDER_ID, "1. Geological Data Acquisition", syn.alpha_files()),
        REPO_ID: InMemoryConnector(REPO_ID, "Central DEM Repository", {"Fixture_Orgoo_UAVLiDAR_DEM_5m.tif": DEM})})
    res = process(con, ProcessRequest(source_url=syn.ALPHA_URL, project_name="Fixture Ürgüü"))
    row = next(r for r in res.terrain_report["rasters"] if r["name"] == "Fixture_Orgoo_UAVLiDAR_DEM_5m.tif")
    assert row["repository_match"] == "similar" and "terrain geometry" in row["used_for"]  # collars inside, CRS stated
    assert res.terrain_report["repository"]["projects"][0]["source"] == "project name entered"
    dd = res.terrain_report["dem_diagnosis"]
    assert dd["reason"] is None and dd["used"] == ["Fixture_Orgoo_UAVLiDAR_DEM_5m.tif"]


def test_cyrillic_parent_folder_name_matches_a_latin_dem_name(monkeypatch):
    monkeypatch.setenv("NGM_DEM_REPOSITORY_URLS", REPO_URL)
    alpha = InMemoryConnector(syn.ALPHA_FOLDER_ID, "1. Geological Data Acquisition", syn.alpha_files(),
                              parents=["1. Exploration Stage", "Фикстур Альфа"])
    con = MultiFolderConnector({syn.ALPHA_FOLDER_ID: alpha,
                                REPO_ID: InMemoryConnector(REPO_ID, "R", {"Fikstur_Alfa_DEM_5m.tif": DEM})})
    res = process(con, ProcessRequest(source_url=syn.ALPHA_URL))
    row = next(r for r in res.terrain_report["rasters"] if r["name"] == "Fikstur_Alfa_DEM_5m.tif")
    assert row["repository_match"] == "name" and res.summary["terrain_status"] == "READY"
