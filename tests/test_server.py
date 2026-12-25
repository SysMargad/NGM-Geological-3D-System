"""The live dashboard service: sessions, isolation, replace-on-success, refresh, clear,
expiry, security headers, CSRF, Google sign-in (mocked Google endpoints), service-account
access gate (mocked IAP verifier) and refusal of unsafe configurations.

All data is SYNTHETIC and in memory; the real Google endpoints are never called.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from ngm3d.cloud_guard import LocalDataStorageError
from ngm3d.connectors import InMemoryConnector
from ngm3d.dashboard.auth import DRIVE_READONLY, ConfigError, GoogleOAuth
from ngm3d.dashboard.server import make_server, parse_holes
from ngm3d.dashboard.sessions import SessionStore
from ngm3d.visualization import decode_payload
from tests.fixtures import synthetic as syn

DEMO = {"NGM_AUTH_MODE": "demo"}
CLIENT_ID = "test-client.apps.googleusercontent.com"
OAUTH_ENV = {"NGM_AUTH_MODE": "oauth", "GOOGLE_OAUTH_CLIENT_ID": CLIENT_ID, "GOOGLE_OAUTH_CLIENT_SECRET": "test-only",
             "NGM_PUBLIC_URL": "http://localhost:8050", "NGM_ALLOWED_DOMAINS": "example.org",
             "NGM_APPROVED_CLOUD_ENV": "true"}
SA_ENV = {"NGM_AUTH_MODE": "service_account", "NGM_ACCESS_GATE": "iap", "NGM_IAP_AUDIENCE": "/projects/1/x",
          "K_SERVICE": "ngm-dashboard"}
TOKEN = "test-access-token-value"


def alpha(**kw):
    return InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files(**kw))


def beta():
    return InMemoryConnector(syn.BETA_FOLDER_ID, syn.BETA_NAME, syn.beta_files())


class Router:
    """Test connector factory: routes a link to the alpha or beta fixture; files can be swapped."""

    def __init__(self):
        self.alpha_kw: dict = {}
        self.sessions = []

    def __call__(self, session):
        from ngm3d.dashboard.demo import MultiFolderConnector

        self.sessions.append((session.user, dict(session.auth or {})))
        return MultiFolderConnector({syn.ALPHA_FOLDER_ID: alpha(**self.alpha_kw), syn.BETA_FOLDER_ID: beta()})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Browser:
    """A minimal browser: one cookie jar, JSON helpers, no automatic redirects."""

    def __init__(self, base: str):
        self.base = base
        self.cookie: str | None = None
        self.opener = urllib.request.build_opener(_NoRedirect)

    def req(self, path, method="GET", body=None, headers=None, csrf=True, raw_body=None):
        h = dict(headers or {})
        data = raw_body
        if method == "POST" and data is None:
            data = json.dumps(body or {}).encode()
        if method == "POST" and csrf:
            h.setdefault("Content-Type", "application/json")
            h.setdefault("X-NGM-Request", "1")
        if self.cookie:
            h["Cookie"] = f"ngm_sid={self.cookie}"
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(r, timeout=60) as resp:
                code, hdrs, raw = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            code, hdrs, raw = exc.code, exc.headers, exc.read()
        sc = hdrs.get("Set-Cookie")
        if sc:
            m = re.match(r"ngm_sid=([^;]*)", sc)
            self.cookie = (m.group(1) or None) if m else self.cookie
        return code, hdrs, raw

    def json(self, path, method="GET", body=None, **kw):
        code, hdrs, raw = self.req(path, method, body, **kw)
        return code, (json.loads(raw) if raw else None)

    def post(self, path, body=None, **kw):
        return self.json(path, "POST", body, **kw)


@pytest.fixture
def start():
    servers = []

    def _start(env, **kw):
        srv = make_server("127.0.0.1", 0, env, **kw)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    yield _start
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.fixture
def demo(start):
    srv, base = start(DEMO)
    return srv, base


# ------------------------------------------------------------------ demo mode: the full flow
def test_generate_model_and_read_it(demo, isolated_tempdir):
    srv, base = demo
    b = Browser(base)
    code, s = b.json("/api/session")
    assert code == 200 and s["auth_mode"] == "demo" and s["authenticated"] and s["model"] is None
    assert [d["url"] for d in s["demo_sources"]] == [syn.ALPHA_URL, syn.BETA_URL]
    assert b.cookie

    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"] and r["status"] == "MODEL_READY" and r["replaced"], r
    assert r["model"]["project_name"] == syn.ALPHA_NAME and r["model"]["synthetic"] is True

    code, hdrs, raw = b.req("/api/model")
    assert code == 200 and hdrs["Content-Type"] == "application/gzip"
    assert hdrs["Cache-Control"].startswith("no-store")
    p = decode_payload(raw)
    assert p["template"] == "NGM-3D-v1" and len(p["readings"]["hole"]) == 213
    for name in ("model_config", "qaqc", "manifest", "schema"):
        code, body = b.json(f"/api/{name}")
        assert code == 200 and body, name
    code, hdrs, raw = b.req("/api/report")
    assert code == 200 and b"not stored" in raw
    code, prog = b.json("/api/progress")
    assert prog["running"] is False and prog["stage"] == "done"
    assert not any(isolated_tempdir.iterdir())  # nothing written while serving


def test_sessions_are_isolated(demo):
    _, base = demo
    a, b = Browser(base), Browser(base)
    assert a.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    b.json("/api/session")
    assert a.cookie != b.cookie
    code, body = b.json("/api/model_config")
    assert code == 404 and body["error_code"] == "NO_MODEL"  # B never sees A's data
    assert b.post("/api/process", {"source_url": syn.BETA_URL})[0] == 200
    assert a.json("/api/session")[1]["model"]["project_name"] == syn.ALPHA_NAME
    assert b.json("/api/session")[1]["model"]["project_name"] == syn.BETA_NAME
    # a forged/unknown cookie gets a fresh empty session, never someone else's
    c = Browser(base)
    c.cookie = "not-a-real-session"
    assert c.json("/api/model_config")[0] == 404 and c.cookie != "not-a-real-session"


def test_clear_session_drops_everything(demo):
    srv, base = demo
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    sess = srv.app.store.get(b.cookie)
    assert sess.model is not None
    code, r = b.post("/api/clear")
    assert code == 200 and r["ok"]
    assert sess.model is None and sess.request is None
    assert b.req("/api/model")[0] == 404
    s = b.json("/api/session")[1]
    assert s["model"] is None and s["request"] is None


def test_failed_load_keeps_previous_model(demo):
    _, base = demo
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    code, r = b.post("/api/process", {"source_url": "https://example.com/folder"})
    assert code == 400 and r["error_code"] == "INVALID_INPUT"
    code, r = b.post("/api/process", {"source_url": "https://drive.google.com/drive/folders/1NotShared00000000000000000"})
    assert code == 403 and r["error_code"] == "NOT_FOUND" and not r["ok"]
    code, r = b.post("/api/process", {"source_url": syn.BETA_URL, "holes": "NOPE*"})
    assert code == 422 and r["error_code"] == "NO_HOLES_MATCH_FILTER"
    # the previous, validated model is still the one served
    s = b.json("/api/session")[1]
    assert s["model"]["project_name"] == syn.ALPHA_NAME and s["request"]["source_url"] == syn.ALPHA_URL
    # a different link that validates replaces it
    code, r = b.post("/api/process", {"source_url": syn.BETA_URL})
    assert code == 200 and r["replaced"]
    assert b.json("/api/session")[1]["model"]["project_name"] == syn.BETA_NAME


def test_refresh_reads_current_source(start):
    router = Router()
    _, base = start(DEMO, connector_factory=router)
    b = Browser(base)
    code, r = b.post("/api/refresh")
    assert code == 409 and r["error_code"] == "NOTHING_LOADED"
    code, first = b.post("/api/process", {"source_url": syn.ALPHA_URL, "holes": "FXDH26*"})
    assert code == 200
    n0 = first["model"]["summary"]["readings_total"]
    code, r = b.post("/api/refresh")
    assert code == 200 and r["source_unchanged"] is True and r["model"]["summary"]["readings_total"] == n0
    router.alpha_kw = {"extra_refresh": True}  # the folder changed in Drive: 9 new readings
    code, r = b.post("/api/refresh")
    assert code == 200 and r["source_unchanged"] is False
    assert r["model"]["summary"]["readings_total"] == n0 + 9
    assert b.json("/api/session")[1]["request"]["holes"] == ["FXDH26*"]  # same request re-read


def test_schema_mapping_needed_then_applied(start):
    folder = "1MappingFolder0000000000000000"
    url = f"https://drive.google.com/drive/folders/{folder}"
    collar = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
              ["ZZDH0001", 600000, 5100000, 1200, 0, -90, 50]]
    px = [["Ref", "Pos", "Fe ppm", "Cu ppm"], ["ZZDH0001", 5, 50000, 100], ["ZZDH0001", 6, 51000, 110]]
    con = InMemoryConnector(folder, "Mapping test", {"collar.csv": syn.csv_bytes(collar), "data.csv": syn.csv_bytes(px)})
    srv, base = start(DEMO, connector_factory=lambda s: con)
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": url})
    assert code == 422 and r["error_code"] == "NEEDS_MAPPING", r
    item = next(i for i in r["schema"]["items"] if i["type"] == "table")
    assert item["blocking"] and item["reason"] == "unplaced_readings" and item["missing"] == ["Hole_ID", "Depth_m"]
    assert "Ref" in item["columns"] and r["candidate"]["request"]["source_url"] == url
    assert b.json("/api/session")[1]["model"] is None  # nothing guessed, nothing shown
    mapping = {"columns": [{"file": "data.csv", "map": {"Ref": "Hole_ID", "Pos": "Depth_m"}}],
               "confirmed_by": "someone-else"}
    code, r = b.post("/api/process", {"source_url": url, "mapping": mapping})
    assert code == 200 and r["ok"], r
    s = b.json("/api/session")[1]
    assert s["mapping"]["columns"][0]["map"] == {"Ref": "Hole_ID", "Pos": "Depth_m"}
    assert "confirmed_by" not in s["mapping"]  # the confirming person is the session user only
    code, r = b.post("/api/process", {"source_url": url, "mapping": {"crs": {"epsg": "x"}}})
    assert code == 400 and r["error_code"] == "INVALID_INPUT"


def test_unit_confirmation_recorded_as_session_user(demo):
    srv, base = demo
    b = Browser(base)
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert r["model"]["schema_pending"] == 2  # unknown table + unknown Bruker units
    mapping = {"units": [{"file": "*Bruker*", "elements": ["Fe", "Ca"], "unit": "percent",
                          "confirmed_by": "forged"}]}
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL, "mapping": mapping})
    assert code == 200 and r["ok"]
    sess = srv.app.store.get(b.cookie)
    assert sess.request["mapping"]["units"][0]["confirmed_by"] == "demo-user"


# ------------------------------------------------------------------ concurrency, expiry, limits
class SlowConnector(InMemoryConnector):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.gate = threading.Event()
        self.entered = threading.Event()

    def list_files(self, root):
        self.entered.set()
        assert self.gate.wait(30)
        return super().list_files(root)


def test_busy_session_and_clear_during_processing(start):
    slow = SlowConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files())
    srv, base = start({**DEMO, "NGM_MAX_CONCURRENT_JOBS": "1"}, connector_factory=lambda s: slow)
    a, other = Browser(base), Browser(base)
    a.json("/api/session")
    out = {}
    th = threading.Thread(target=lambda: out.update(r=a.post("/api/process", {"source_url": syn.ALPHA_URL})))
    th.start()
    assert slow.entered.wait(10)
    code, prog = a.json("/api/progress")
    assert prog["running"] and prog["stage"] == "discover_drillholes"
    code, r = a.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 409 and r["error_code"] == "BUSY"
    code, r = other.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 429 and r["error_code"] == "SERVER_BUSY"
    assert a.post("/api/clear")[0] == 200  # user clears while the job runs
    slow.gate.set()
    th.join(30)
    code, r = out["r"]
    assert code == 409 and r["error_code"] == "SESSION_CLEARED"  # the late result is discarded
    assert a.json("/api/session")[1]["model"] is None


def test_session_expiry_and_limit(start):
    now = [1000.0]
    store = SessionStore(idle_seconds=60, max_age_seconds=180, max_sessions=2, clock=lambda: now[0])
    srv, base = start(DEMO, store=store)
    a = Browser(base)
    assert a.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    sess = store.get(a.cookie)
    now[0] += 61  # idle timeout
    code, _, _ = a.req("/api/model")
    assert code == 404 and sess.model is None and sess.user is None  # wiped, new empty session
    # absolute lifetime: active every 50 s (never idle 60 s) but older than 180 s
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.BETA_URL})[0] == 200
    for _ in range(3):
        now[0] += 50
        assert b.json("/api/session")[1]["model"] is not None
    now[0] += 50
    assert b.json("/api/session")[1]["model"] is None
    # limit: the least recently used idle session is evicted (and wiped)
    now[0] += 1000  # everything above has expired
    c, d, e = Browser(base), Browser(base), Browser(base)
    assert c.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    sc = store.get(c.cookie)
    now[0] += 1
    d.json("/api/session")
    now[0] += 1
    e.json("/api/session")
    assert len(store) <= 2 and sc.model is None


# ------------------------------------------------------------------ HTTP hardening
def test_security_and_cache_headers(start):
    _, base = start({**DEMO, "NGM_PUBLIC_URL": "https://dashboard.example.org"})
    b = Browser(base)
    code, hdrs, body = b.req("/")
    assert code == 200 and b"NGM" in body
    assert "frame-ancestors 'none'" in hdrs["Content-Security-Policy"]
    assert hdrs["X-Content-Type-Options"] == "nosniff" and hdrs["X-Frame-Options"] == "DENY"
    assert hdrs["Referrer-Policy"] == "no-referrer" and hdrs["Cache-Control"].startswith("no-store")
    assert "max-age=31536000" in hdrs["Strict-Transport-Security"]
    code, hdrs, _ = b.req("/api/session")
    assert hdrs["Cache-Control"].startswith("no-store") and hdrs["Pragma"] == "no-cache"
    cookie = hdrs["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" in cookie
    code, hdrs, _ = b.req("/static/app.js")
    assert code == 200 and hdrs["Cache-Control"] == "no-cache"  # code only, no data; revalidated
    code, hdrs, page = b.req("/")
    m = re.search(r'src="static/i18n\.js\?v=([0-9a-f]{12})"', page.decode() if isinstance(page, bytes) else page)
    assert m, "the page loads its scripts by content version (no stale i18n after a deployment)"
    code, hdrs, _ = b.req(f"/static/i18n.js?v={m.group(1)}")
    assert code == 200 and "immutable" in hdrs["Cache-Control"] and "private" in hdrs["Cache-Control"]
    code, _, body = b.req("/vendor/plotly.min.js")
    assert code == 200 and len(body) > 1_000_000
    code, health = b.json("/healthz")
    assert code == 200 and health["ok"] is True and health["template"] == "NGM-3D-v1"
    assert set(health) == {"ok", "template", "engine_version", "terrain", "terrain_in_process", "server", "sessions",
                           "dem_repositories_configured", "memory", "maps", "raster_terrain",
                           "legacy_raster_terrain", "auto_continue", "drive_access"}  # nothing else (v4.7: process start, policy,
    # link count; v4.8: memory budget and use - numbers and state codes only; v4.9: map configured - never the key)
    assert health["maps"] == {"configured": False, "enabled": False, "map_id": False}
    assert all(v is None or isinstance(v, (int, float)) or k in ("state", "source", "budget_source")
               for k, v in health["memory"].items())
    assert set(health["server"]) == {"boot_id", "uptime_s", "started_at", "commit", "memory"}
    assert health["sessions"]["persistent"] is False
    assert health["server"]["commit"] is None  # v5.0: the host's RENDER_GIT_COMMIT only (not set here)
    assert isinstance(health["dem_repositories_configured"], int)  # a count - never the links


def test_plain_http_cookie_not_secure(demo):
    _, base = demo
    code, hdrs, _ = Browser(base).req("/api/session")
    assert "Secure" not in hdrs["Set-Cookie"] and "Strict-Transport-Security" not in hdrs


@pytest.mark.parametrize("path", ["/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fserver.py",
                                  "/static/../../cli.py", "/api/../../pyproject.toml", "/config/system.yaml",
                                  "/tests/fixtures/synthetic.py"])
def test_no_traversal_or_private_files(demo, path):
    _, base = demo
    code, _, body = Browser(base).req(path)
    assert code == 404 and b"import" not in body


def test_post_requires_csrf_header_json_and_same_origin(demo):
    _, base = demo
    b = Browser(base)
    b.json("/api/session")
    assert b.post("/api/clear", csrf=False, headers={"Content-Type": "application/json"})[0] == 403
    assert b.post("/api/clear", headers={"Content-Type": "text/plain"})[0] == 403
    assert b.post("/api/clear", headers={"Origin": "https://evil.example"})[0] == 403
    assert b.post("/api/clear", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    host = base.split("//")[1]
    assert b.post("/api/clear", headers={"Origin": f"http://{host}", "Sec-Fetch-Site": "same-origin"})[0] == 200
    code, _, _ = b.req("/api/clear", "POST", raw_body=b"x" * (300 * 1024))
    assert code == 413
    assert b.req("/api/process", "POST", raw_body=b"[1,2]")[0] == 400


def test_hole_filter_input_validated():
    assert parse_holes("ABDH2601, ABDH2602;ABDH26*") == ["ABDH2601", "ABDH2602", "ABDH26*"]
    assert parse_holes(["X1", "X2"]) == ["X1", "X2"] and parse_holes("") is None
    for bad in ("$(curl evil)", "a/b", "x" * 41, ",".join(["H1"] * 501)):
        with pytest.raises(ValueError):
            parse_holes(bad)


def test_logs_contain_no_data(demo, caplog):
    _, base = demo
    caplog.set_level(logging.DEBUG)
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL, "project_name": "Secret Project"})[0] == 200
    assert b.post("/api/process", {"source_url": "https://drive.google.com/drive/folders/1Missing000000000000000000"})[0] == 403
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "process status=MODEL_READY" in text
    for leak in (syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, "Secret Project", "FXDH", "Alpha North", "1Missing", "Easting"):
        assert leak not in text, leak


# ------------------------------------------------------------------ Google sign-in (mocked Google)
def _id_token(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"


class FakeGoogle:
    def __init__(self, email="geologist@example.org", scope=None, verified=True, nonce_override=None, token_status=200):
        self.email, self.verified = email, verified
        self.scope = scope if scope is not None else f"openid email {DRIVE_READONLY}"
        self.nonce_override, self.token_status = nonce_override, token_status
        self.nonce = None
        self.calls = []

    def __call__(self, method, url, data, headers):
        self.calls.append((method, url, dict(data or {}), dict(headers or {})))
        if url == GoogleOAuth.TOKEN_URL:
            if self.token_status != 200:
                return self.token_status, {"error": "invalid_grant"}
            claims = {"aud": CLIENT_ID, "iss": "https://accounts.google.com",
                      "nonce": self.nonce_override or self.nonce, "email": self.email}
            return 200, {"access_token": TOKEN, "expires_in": 3599, "scope": self.scope,
                         "id_token": _id_token(claims), "token_type": "Bearer"}
        if url == GoogleOAuth.USERINFO_URL:
            assert headers["Authorization"] == f"Bearer {TOKEN}"
            return 200, {"email": self.email, "email_verified": self.verified}
        if url == GoogleOAuth.REVOKE_URL:
            return 200, {}
        raise AssertionError(url)

    def revoked(self) -> bool:
        return any(u == GoogleOAuth.REVOKE_URL and d.get("token") == TOKEN for _, u, d, _ in self.calls)


def _sign_in(b: Browser, google: FakeGoogle, state_override=None):
    code, hdrs, _ = b.req("/auth/login")
    assert code == 302
    loc = urllib.parse.urlsplit(hdrs["Location"])
    q = dict(urllib.parse.parse_qsl(loc.query))
    google.nonce = q["nonce"]
    code, hdrs, _ = b.req("/auth/callback?" + urllib.parse.urlencode({"state": state_override or q["state"],
                                                                     "code": "auth-code"}))
    assert code == 302
    return q, hdrs["Location"]


@pytest.fixture
def oauth(start):
    def _make(google, env=None):
        router = Router()
        srv, base = start({**OAUTH_ENV, **(env or {})}, connector_factory=router, oauth_http=google)
        return srv, base, router
    return _make


def test_oauth_sign_in_process_and_sign_out(oauth):
    google = FakeGoogle()
    srv, base, router = oauth(google)
    b = Browser(base)
    code, s = b.json("/api/session")
    assert s["auth_mode"] == "oauth" and not s["authenticated"] and b.cookie is None  # nothing created
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 401 and r["error_code"] == "NOT_SIGNED_IN"

    code, hdrs, _ = b.req("/auth/login")
    pre_login_sid = b.cookie
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(hdrs["Location"]).query))
    assert hdrs["Location"].startswith(GoogleOAuth.AUTH_URL)
    assert q["client_id"] == CLIENT_ID and q["code_challenge_method"] == "S256" and q["access_type"] == "offline"
    assert q["prompt"] == "consent select_account"  # v4.7: Google issues a refresh token (server memory only)
    assert q["scope"].split() == ["openid", "email", DRIVE_READONLY] and q["hd"] == "example.org"
    assert q["redirect_uri"] == "http://localhost:8050/auth/callback" and "client_secret" not in hdrs["Location"]
    google.nonce = q["nonce"]
    code, hdrs, _ = b.req("/auth/callback?" + urllib.parse.urlencode({"state": q["state"], "code": "c"}))
    assert code == 302 and hdrs["Location"] == "/"
    assert b.cookie and b.cookie != pre_login_sid  # session ID rotated at sign-in
    token_call = next(c for c in google.calls if c[1] == GoogleOAuth.TOKEN_URL)
    assert token_call[2]["code_verifier"] and token_call[2]["grant_type"] == "authorization_code"

    code, hdrs, raw = b.req("/api/session")
    s = json.loads(raw)
    assert s["authenticated"] and s["user"] == "geologist@example.org"
    assert TOKEN.encode() not in raw  # the Google token never reaches the browser
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"]
    assert router.sessions[-1][0] == "geologist@example.org"
    assert router.sessions[-1][1]["access_token"] == TOKEN  # Drive is read with the user's own token

    code, r = b.post("/api/logout")
    assert code == 200 and google.revoked() and b.cookie is None
    assert len(srv.app.store) == 0
    assert b.json("/api/model")[0] == 401


@pytest.mark.parametrize("google,code", [
    (FakeGoogle(email="someone@gmail.com"), "NOT_ALLOWED"),
    (FakeGoogle(scope="openid email"), "DRIVE_SCOPE_NOT_GRANTED"),
    (FakeGoogle(scope=f"openid email {DRIVE_READONLY} https://www.googleapis.com/auth/drive"), "SCOPE_TOO_BROAD"),
    (FakeGoogle(nonce_override="replayed"), "OAUTH_ID_TOKEN"),
    (FakeGoogle(verified=False), "OAUTH_USERINFO"),
    (FakeGoogle(token_status=400), "OAUTH_TOKEN"),
])
def test_oauth_refusals(oauth, google, code):
    srv, base, _ = oauth(google)
    b = Browser(base)
    _, loc = _sign_in(b, google)
    assert loc == f"/#auth_error={code}"
    assert not b.json("/api/session")[1]["authenticated"]
    if code != "OAUTH_TOKEN":
        assert google.revoked()  # a refused token is revoked immediately
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 401


def test_oauth_state_mismatch_and_denied(oauth):
    google = FakeGoogle()
    _, base, _ = oauth(google)
    b = Browser(base)
    _, loc = _sign_in(b, google, state_override="forged")
    assert loc == "/#auth_error=OAUTH_STATE"
    assert not any(c[1] == GoogleOAuth.TOKEN_URL for c in google.calls)  # no code exchange
    code, hdrs, _ = Browser(base).req("/auth/callback?error=access_denied")
    assert hdrs["Location"] == "/#auth_error=OAUTH_DENIED"
    code, hdrs, _ = Browser(base).req("/auth/callback?state=x&code=y")  # no sign-in was started
    assert hdrs["Location"] == "/#auth_error=OAUTH_STATE"


def test_render_environment_uses_render_url(start):
    env = {"NGM_AUTH_MODE": "oauth", "GOOGLE_OAUTH_CLIENT_ID": CLIENT_ID, "GOOGLE_OAUTH_CLIENT_SECRET": "test-only",
           "NGM_ALLOWED_DOMAINS": "example.org", "RENDER": "true",
           "RENDER_EXTERNAL_URL": "https://ngm-3d-dashboard.onrender.com"}
    srv, base = start(env, connector_factory=Router(), oauth_http=FakeGoogle())
    assert srv.app.cloud_env == "RENDER"
    code, hdrs, _ = Browser(base).req("/auth/login")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(hdrs["Location"]).query))
    assert q["redirect_uri"] == "https://ngm-3d-dashboard.onrender.com/auth/callback"
    assert "Secure" in hdrs["Set-Cookie"] and "Strict-Transport-Security" in hdrs
    with pytest.raises(LocalDataStorageError):  # the same settings outside Render are refused
        make_server("127.0.0.1", 0, {**env, "RENDER": ""}, connector_factory=Router())


def test_oauth_allowlist_by_email(oauth):
    google = FakeGoogle(email="contractor@gmail.com")
    _, base, _ = oauth(google, {"NGM_ALLOWED_EMAILS": "contractor@gmail.com"})
    b = Browser(base)
    _, loc = _sign_in(b, google)
    assert loc == "/" and b.json("/api/session")[1]["user"] == "contractor@gmail.com"


def test_oauth_token_expiry_keeps_model_until_new_sign_in(oauth):
    google = FakeGoogle()
    srv, base, _ = oauth(google)
    b = Browser(base)
    _sign_in(b, google)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    srv.app.store.get(b.cookie).auth["expires_at"] = time.time() - 1
    code, r = b.post("/api/refresh")
    assert code == 401 and r["error_code"] == "AUTH_EXPIRED"
    assert b.req("/api/model")[0] == 200  # still visible in this session; no new Drive reads


# ------------------------------------------------------------------ service account behind IAP
def _iap_verifier(token, audience):
    assert audience == SA_ENV["NGM_IAP_AUDIENCE"]
    if not token.startswith("valid:"):
        raise ValueError("bad signature")
    return {"email": token.split(":", 1)[1]}


def test_service_account_requires_gate_identity(start):
    router = Router()
    _, base = start(SA_ENV, connector_factory=router, iap_verifier=_iap_verifier)
    anon = Browser(base)
    code, r = anon.json("/api/session")
    assert code == 401 and r["error_code"] == "ACCESS_GATE"
    assert anon.req("/api/session", headers={"X-Goog-IAP-JWT-Assertion": "forged"})[0] == 401

    a = Browser(base)
    ha = {"X-Goog-IAP-JWT-Assertion": "valid:a@example.org"}
    assert a.post("/api/process", {"source_url": syn.ALPHA_URL}, headers=ha)[0] == 200
    assert a.json("/api/session", headers=ha)[1]["user"] == "a@example.org"
    # the same cookie presented with another identity never reaches A's data
    hb = {"X-Goog-IAP-JWT-Assertion": "valid:b@example.org"}
    code, body = a.json("/api/model_config", headers=hb)
    assert code == 404 and body["error_code"] == "NO_MODEL"


# ------------------------------------------------------------------ unsafe configurations refused
@pytest.mark.parametrize("env,exc", [
    ({**OAUTH_ENV, "NGM_APPROVED_CLOUD_ENV": ""}, LocalDataStorageError),  # real data, local machine
    ({**SA_ENV, "K_SERVICE": ""}, LocalDataStorageError),
    ({**OAUTH_ENV, "GOOGLE_OAUTH_CLIENT_ID": ""}, ConfigError),
    ({**OAUTH_ENV, "NGM_PUBLIC_URL": "http://dashboard.example.org"}, ConfigError),  # no https
    ({**OAUTH_ENV, "NGM_ALLOWED_DOMAINS": ""}, ConfigError),  # nobody named
    ({**SA_ENV, "NGM_ACCESS_GATE": ""}, ConfigError),  # service account without access control
    ({**SA_ENV, "NGM_IAP_AUDIENCE": ""}, ConfigError),
    ({**SA_ENV, "NGM_ACCESS_GATE": "codespaces"}, ConfigError),  # not inside a Codespace
    ({"NGM_AUTH_MODE": "public"}, ConfigError),
    ({**DEMO, "NGM_SESSION_IDLE_MINUTES": "abc"}, ConfigError),
])
def test_unsafe_configuration_refused(env, exc):
    with pytest.raises(exc):
        make_server("127.0.0.1", 0, env, connector_factory=Router())


def test_default_mode_is_oauth_and_needs_configuration():
    with pytest.raises(ConfigError):
        make_server("127.0.0.1", 0, {}, connector_factory=Router())


# ------------------------------------------------------------------ v4: audit, discovery, terrain, cancel
def test_audit_discovery_and_terrain_endpoints(demo):
    _, base = demo
    b = Browser(base)
    assert b.post("/api/process", {"source_url": syn.ALPHA_URL})[0] == 200
    code, a = b.json("/api/audit")
    assert code == 200 and a["summary"]["holes_discovered"] == len(a["holes"]) == 8
    assert {h["Hole_ID"] for h in a["holes"] if h["Exclusion_Reason"]} == {"FXDH2604", "FXDH2701", "FXHD2605"}
    code, d = b.json("/api/discovery")
    assert code == 200 and [s["key"] for s in d["steps"]][:2] == ["project", "listing"]
    code, t = b.json("/api/terrain_report")
    assert code == 200 and t["status"] == "NO_TERRAIN" and t["rasters"] == []
    code, body = b.json("/api/terrain")
    assert code == 404 and body["error_code"] == "NO_TERRAIN"  # nothing is invented when no raster exists
    code, s = b.json("/api/session")
    assert s["model"]["summary"]["terrain_status"] == "NO_TERRAIN"


def test_cancel_running_job_keeps_nothing(start):
    slow = SlowConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files())
    _, base = start(DEMO, connector_factory=lambda s: slow)
    a = Browser(base)
    a.json("/api/session")
    assert a.post("/api/cancel")[1] == {"ok": True, "running": False}
    out = {}
    th = threading.Thread(target=lambda: out.update(r=a.post("/api/process", {"source_url": syn.ALPHA_URL})))
    th.start()
    assert slow.entered.wait(10)
    code, r = a.post("/api/cancel")
    assert code == 200 and r["running"] is True
    slow.gate.set()
    th.join(30)
    code, r = out["r"]
    assert code == 409 and r["error_code"] == "CANCELLED"
    assert a.json("/api/session")[1]["model"] is None


def test_healthz_commit_is_a_short_hash_from_the_host_only(monkeypatch):
    from ngm3d.dashboard.server import _deployed_commit
    monkeypatch.setenv("RENDER_GIT_COMMIT", "6C940ECAB1234567890ABCDEF1234567890ABCDE")
    assert _deployed_commit() == "6c940ec"
    for junk in ("", "main", "not-a-hash; x=1", "abc"):
        monkeypatch.setenv("RENDER_GIT_COMMIT", junk)
        assert _deployed_commit() is None


# ------------------------------------------------------------------ v5.3 default project link
def test_default_source_accepts_only_a_drive_folder_link():
    from ngm3d import config
    folder = f"https://drive.google.com/drive/folders/{syn.ALPHA_FOLDER_ID}?usp=drive_link"
    assert config.default_source({"NGM_DEFAULT_SOURCE_URL": folder}) == folder
    assert config.default_source({}) is None
    assert config.default_source({"NGM_DEFAULT_SOURCE_URL": "https://example.com/folders/x"}) is None
    assert config.default_source({"NGM_DEFAULT_SOURCE_URL": "https://drive.google.com/file/d/1Abcdefghijklmnopqrstuvwxyz/view"}) is None


def test_default_source_is_given_to_signed_in_users_only(oauth, monkeypatch):
    folder = f"https://drive.google.com/drive/folders/{syn.ALPHA_FOLDER_ID}"
    monkeypatch.setenv("NGM_DEFAULT_SOURCE_URL", folder)
    google = FakeGoogle()
    srv, base, router = oauth(google)
    b = Browser(base)
    s = b.json("/api/session")[1]
    assert s["default_source"] is None and s["default_source_set"] is True  # never handed to an anonymous page
    _sign_in(b, google)
    s = b.json("/api/session")[1]
    assert s["authenticated"] and s["default_source"] == folder


# ------------------------------------------------------------------ v5.4 shared reader (service account behind sign-in)
SHARED = {"NGM_DRIVE_ACCESS": "service_account", "GOOGLE_SERVICE_ACCOUNT_JSON": "{\"type\": \"service_account\"}"}


def test_shared_reader_needs_the_key_and_named_users():
    from ngm3d.dashboard.auth import AuthSettings

    env = {**OAUTH_ENV, "NGM_DRIVE_ACCESS": "service_account"}
    with pytest.raises(ConfigError, match="GOOGLE_SERVICE_ACCOUNT_JSON"):
        AuthSettings.from_env(env).validate(env)
    env = {**OAUTH_ENV, **SHARED, "NGM_ALLOW_ANY_GOOGLE_ACCOUNT": "true"}
    with pytest.raises(ConfigError, match="NGM_ALLOWED_EMAILS"):
        AuthSettings.from_env(env).validate(env)
    env = {**OAUTH_ENV, "NGM_DRIVE_ACCESS": "everyone"}
    with pytest.raises(ConfigError, match="NGM_DRIVE_ACCESS"):
        AuthSettings.from_env(env).validate(env)
    env = {**OAUTH_ENV, **SHARED}
    AuthSettings.from_env(env).validate(env)  # valid


def test_shared_reader_signs_in_with_email_only_and_reads_through_the_service_account(oauth):
    google = FakeGoogle(scope="openid email")  # no Drive scope requested or granted
    srv, base, router = oauth(google, SHARED)
    b = Browser(base)
    code, hdrs, _ = b.req("/auth/login")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(hdrs["Location"]).query))
    assert q["scope"].split() == ["openid", "email"] and q["access_type"] == "online" and q["prompt"] == "select_account"
    q, loc = _sign_in(b, google)
    code, s = b.json("/api/session")
    assert s["authenticated"] and s["drive_access"] == "service_account"
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 200 and r["ok"], r
    assert b.json("/healthz")[1]["drive_access"] == "service_account"


def test_shared_reader_still_refuses_accounts_off_the_allowlist(oauth):
    google = FakeGoogle(email="someone@elsewhere.com", scope="openid email")
    srv, base, router = oauth(google, SHARED)
    b = Browser(base)
    _sign_in(b, google)
    code, s = b.json("/api/session")
    assert not s["authenticated"]
    assert google.revoked()
    code, r = b.post("/api/process", {"source_url": syn.ALPHA_URL})
    assert code == 401
