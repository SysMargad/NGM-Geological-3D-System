"""NGM | Geological 3D Dashboard - live service.

One page (the standard template NGM-3D-v1) and a small JSON API. A user pastes a Google
Drive folder link; the server reads the folder live with that user's authorisation,
processes it in memory (engine.process) and serves the resulting model only to the same
user's session. Nothing is written to disk, nothing is cached, nothing is logged except
event codes and durations.

Routes
  GET  /                      dashboard page          GET  /api/session    who am I, what is loaded
  GET  /static/*, /vendor/*   code (no data)          GET  /api/progress   stage of the running job
  GET  /healthz               liveness                GET  /api/model      3D model payload (gzip JSON)
  GET  /auth/login            Google sign-in          GET  /api/model_config | qaqc | manifest | schema | report | audit | discovery
  GET  /api/terrain           terrain patches (gzip JSON, 404 when none) | /api/terrain_report
  GET  /api/job               result of the session's background job (POST /api/process {"async": true})
  GET  /auth/callback         OAuth redirect target   POST /api/process    {source_url, holes?, project_name?, mapping?}
  POST /api/refresh           re-read current link    POST /api/clear      drop the loaded dataset
  POST /api/cancel            stop the running job (nothing is stored)
  POST /api/drive-test        Google Drive connection test {source_url}: six minimal steps, signed-in user only
  POST /api/terrain           retry terrain / load another area's terrain {area?, async?} - drillhole files not re-read
  POST /api/logout            sign out (token revoked, session destroyed)
  GET  /api/heartbeat         keep-alive while the page is open: session timing, server start (never renews the idle timeout)
  POST /api/activity          the user is active in the page (renews the idle timeout)
  POST /api/crs               confirm the collar CRS {crs_epsg} - also while an import runs (applied before terrain)
  POST /api/resume            run the action interrupted by an expired Google sign-in (same account signed in again)
  GET  /api/maps-config       v4.9 Google Maps (browser) settings: browser key, map ID, consent state - signed in only
  GET  /api/map               v4.9 WGS84 collar positions + surface traces of the loaded model (pyproj; no Google call)
  POST /api/map-consent       v4.9 the user confirms the project location may be shown on Google Maps {given}
  POST /api/client-error      v4.9 the page reports which step of loading / drawing failed (codes only, logged)
  GET  /api/ip                v5.4 IP 3D inversion grids of the loaded model: entries, checks, load state
  POST /api/ip                v5.4 {action: scan | load | unload, key}: list / stream one grid (background, admitted)
  GET  /api/ip_grid           v5.4 ?key=&prop=eta|rho&vmin=&below=1 -> the cells of one loaded grid to draw (gzip JSON)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping

from .. import TEMPLATE_ID, config
from .. import memory as memwatch
from ..geo import map_payload
from ..cloud_guard import require_cloud
from ..connectors.base import SourceAccessError, SourceConnector
from ..connectors.urls import InvalidSourceURL, parse_drive_url
from ..discovery.provenance import DATASETS
from ..coordinator import RunStages, outcome_state
from ..engine import (RESOLUTIONS, STAGES, ModelResult, ProcessRequest, area_reuse, code_location, context_rows,
                      continue_update,
                      files_waiting, process, public_diagnostic, sanitize_mapping, terrain_update)
from ..util import release_memory, scrub_secrets
from . import ip_service
from .auth import DRIVE_READONLY, WRITE_SCOPES, AuthError, AuthSettings, ConfigError, GoogleOAuth, iap_identity
from .sessions import Session, SessionLimitError, SessionStore

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE = "ngm_sid"
CSP = ("default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; object-src 'none'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")



def maps_csp(nonce: str) -> str:
    """v4.9: the page's CSP when Google Maps is configured - Google's recommended strict (nonce-based) policy:
    only this page's own nonced scripts run, and the scripts they load (the Maps JavaScript API) are trusted by
    'strict-dynamic'; images / data from the Google Maps hosts only (Maps JavaScript API CSP guide)."""
    return (f"default-src 'self'; script-src 'nonce-{nonce}' 'strict-dynamic' 'unsafe-eval' blob: https:; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "img-src 'self' data: blob: https://*.googleapis.com https://*.gstatic.com *.google.com *.googleusercontent.com; "
            "connect-src 'self' https://*.googleapis.com *.google.com https://*.gstatic.com data: blob:; "
            "font-src 'self' https://fonts.gstatic.com; frame-src *.google.com; worker-src blob:; object-src 'none'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


_SCRIPT_TAG = re.compile(rb"<script(?=[\s>])")
_CLIENT_TOKEN = re.compile(r"^[A-Za-z0-9_]{1,40}$")  # codes / exception class names only
_CLIENT_ENDPOINT = re.compile(r"^[a-z0-9_\-]{1,40}$")  # one of this server's API path names, no query


class _Offline:
    """v4.9: no Google Drive access - a CRS rebuild from the session's packed tables reads nothing."""


SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}
NO_STORE = "no-store, max-age=0"
ERROR_HTTP = {"INVALID_URL": 400, "NOT_A_FOLDER": 400, "NOT_SIGNED_IN": 401, "AUTH_EXPIRED": 401,
              "ACCESS_DENIED": 403, "NOT_FOUND": 403, "NO_CREDENTIALS": 503, "BAD_CREDENTIALS": 503,
              "SCOPE_NOT_READONLY": 503, "EMPTY_SOURCE": 422, "NEEDS_MAPPING": 422, "NO_MODEL": 422,
              "NO_HOLES_MATCH_FILTER": 422, "TOO_MANY_FILES": 422, "FILE_TOO_LARGE": 422, "DRIVE_ERROR": 502,
              "DRIVE_BACKEND_UNAVAILABLE": 502,
              "DRIVE_API_DISABLED": 503, "CANCELLED": 409, "INTERNAL_ERROR": 500,
              # Google Drive outcomes by actual reason (connectors/drive_errors.py) - a rate limit is 429,
              # never 403; a permission or membership refusal is 403; a missing OAuth scope is 401
              "RATE_LIMITED": 429, "QUOTA_EXCEEDED": 429, "SHARED_DRIVE_ACCESS": 403, "OAUTH_SCOPE": 401,
              "APP_NOT_AUTHORIZED": 403, "DOMAIN_POLICY": 403, "DOWNLOAD_RESTRICTED": 403,
              "DOWNLOAD_QUOTA_EXCEEDED": 429, "SHORTCUT_BROKEN": 422, "RANGE_UNSUPPORTED": 422,
              # this server's own limits (memory of the instance, processing time)
              "OUT_OF_MEMORY": 503, "TIME_LIMIT": 503, "NO_TERRAIN_CONTEXT": 409,
              "MEMORY_BUDGET": 503,  # v4.8: a job not started / stopped to keep the instance alive
              "LEGACY_TERRAIN_DISABLED": 409}  # v4.9: project rasters are not read (Google Maps in the browser)
AUDIT_KEYS = ("holes_discovered", "holes_absolute_3d", "holes_relative_only", "holes_excluded", "holes_filtered_out",
              "holes_by_exclusion_reason", "collars_dem_derived", "collars_measured_elevation")
_HOLE_TOKEN = re.compile(r"^[A-Za-z0-9*?_.\-]{1,40}$")


_ASSET_RE = re.compile(rb'(src|href)="(static/[A-Za-z0-9_.-]+\.(?:js|css))"')


def _versioned_assets(html: bytes) -> bytes:
    def ver(m: "re.Match[bytes]") -> bytes:
        name = m.group(2).decode()
        try:
            digest = hashlib.sha256((STATIC_DIR / name[len("static/"):]).read_bytes()).hexdigest()[:12]
        except OSError:
            return m.group(0)
        return m.group(1) + b'="' + m.group(2) + b"?v=" + digest.encode() + b'"'
    return _ASSET_RE.sub(ver, html)


def _consent_key(m: Any) -> str:
    src = getattr(m, "source", None) or {}
    return hashlib.sha256(f"{src.get('type')}|{src.get('id')}".encode()).hexdigest()[:16]


def _consent_ok(s: Session) -> bool:
    return bool(s.model is not None and s.map_consent and s.map_consent == _consent_key(s.model))


def plotly_js_path() -> Path | None:
    try:
        import plotly

        p = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
        return p if p.exists() else None
    except ImportError:
        return None


def _deployed_commit() -> str | None:
    """Short hash of the deployed commit (Render sets RENDER_GIT_COMMIT); a hex hash only, nothing else."""
    v = os.environ.get("RENDER_GIT_COMMIT", "").strip().lower()
    return v[:7] if re.fullmatch(r"[0-9a-f]{7,40}", v) else None


def _clean(v: Any, limit: int) -> str:
    return re.sub(r"[\x00-\x1f]", " ", str(v or "")).strip()[:limit]


def parse_holes(value: Any) -> list[str] | None:
    items = value if isinstance(value, list) else re.split(r"[,\s;]+", str(value or ""))
    holes = [str(h).strip() for h in items if str(h).strip()]
    if len(holes) > 500 or any(not _HOLE_TOKEN.match(h) for h in holes):
        raise ValueError("Hole filter: use hole IDs or patterns such as ABDH26*, separated by commas.")
    return holes or None


@dataclass
class ServerConfig:
    auth: AuthSettings
    idle_seconds: float = 7200
    max_age_seconds: float = 8 * 3600
    warn_seconds: float = 600
    heartbeat_seconds: float = 240
    max_sessions: int = 20
    max_jobs: int = 1
    max_body: int = 256 * 1024
    max_job_seconds: float = 20 * 60  # every stage ends inside this (engine.StageClock); hard stop after it
    job_result_seconds: float = 15 * 60  # a finished background job's answer is kept this long
    max_terrain_contexts: int = 2  # sessions that keep a terrain-retry context (memory bound)
    hard_stop_grace_s: float = 60  # a single step that overruns the job limit is stopped after this
    # v4.9 Google Maps in the browser (key from the environment only; empty = not configured)
    maps: dict[str, Any] = field(default_factory=lambda: config.maps_settings({}))

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "ServerConfig":
        srv = config.system().get("server", {})

        def num(name: str, default: float) -> float:
            try:
                return float(env.get(name) or default)
            except ValueError:
                raise ConfigError(f"{name} must be a number") from None

        return cls(auth=AuthSettings.from_env(env),
                   idle_seconds=num("NGM_SESSION_IDLE_MINUTES", srv.get("session_idle_minutes", 120)) * 60,
                   max_age_seconds=num("NGM_SESSION_MAX_HOURS", srv.get("session_max_hours", 8)) * 3600,
                   warn_seconds=num("NGM_SESSION_WARN_MINUTES", srv.get("session_warn_minutes", 10)) * 60,
                   heartbeat_seconds=float(srv.get("heartbeat_seconds", 240)),
                   max_sessions=int(num("NGM_MAX_SESSIONS", srv.get("max_sessions", 20))),
                   max_jobs=int(num("NGM_MAX_CONCURRENT_JOBS", srv.get("max_concurrent_jobs", 1))),
                   max_body=int(srv.get("max_request_kb", 256)) * 1024,
                   max_job_seconds=num("NGM_MAX_JOB_MINUTES", srv.get("max_job_minutes", 20)) * 60,
                   job_result_seconds=float(srv.get("job_result_minutes", 15)) * 60,
                   max_terrain_contexts=int(srv.get("max_terrain_contexts", 2)),
                   maps=config.maps_settings(env))


ConnectorFactory = Callable[[Session], SourceConnector]


class App:
    """Shared state of one server process (sessions live here, in memory)."""

    def __init__(self, cfg: ServerConfig, connector_factory: ConnectorFactory, *, cloud_env: str | None = None,
                 oauth: GoogleOAuth | None = None, iap_verifier=None, demo_sources: list[dict] | None = None,
                 store: SessionStore | None = None, probe_factory: ConnectorFactory | None = None):
        self.cfg = cfg
        self.connector_factory = connector_factory
        # the connection test gets its own connector (a shared service-account connector may be busy)
        self.probe_factory = probe_factory or connector_factory
        self.testing: set[str] = set()  # sessions running a connection test (one at a time each)
        self.testing_lock = threading.Lock()
        self.cloud_env = cloud_env
        self.oauth = oauth
        self.iap_verifier = iap_verifier
        self.demo_sources = demo_sources or []
        # `is None`: an empty SessionStore is falsy (it has __len__)
        self.store = store if store is not None else SessionStore(cfg.idle_seconds, cfg.max_age_seconds,
                                                                  cfg.max_sessions)
        self.jobs = threading.BoundedSemaphore(max(1, cfg.max_jobs))
        # sessions holding a terrain-retry context, oldest first (at most cfg.max_terrain_contexts)
        self.contexts: OrderedDict[str, Session] = OrderedDict()
        self.contexts_lock = threading.Lock()
        # v4.7: this server process (sessions are in its memory only - a restart loses them all)
        self.boot_id = secrets.token_hex(6)
        self.started_at = time.time()
        self.store.on_end = self.session_ended
        # v4.8: container memory (cgroup) sampled in the background - budget, peak per job, stop at the
        # hard limit; the `memory state=` log lines before a restart show whether memory was the cause
        self.memory = memwatch.Watch()
        m = memwatch.current()
        b = memwatch.budget(m.get("container_limit_mb"))
        log.info("server start boot=%s idle_min=%d max_hours=%.1f memory_source=%s container_limit_mb=%s "
                 "used_mb=%s target_mb=%s soft_mb=%s hard_mb=%s oom_kills=%s", self.boot_id, cfg.idle_seconds // 60,
                 cfg.max_age_seconds / 3600, m.get("source"), m.get("container_limit_mb"), m.get("used_mb"),
                 b.target_mb, b.soft_mb, b.hard_mb, m.get("oom_kills"))

    def session_ended(self, s: Session, reason: str) -> None:
        """A session ends (sign-out, idle timeout, maximum lifetime, eviction): its terrain context
        is released and its Google tokens are revoked - nothing of it stays in memory."""
        self.keep_context(s, None)
        auth = s.auth or {}
        tokens = [t for t in (auth.get("refresh_token"), auth.get("access_token")) if t]
        if tokens and self.oauth is not None:
            oauth = self.oauth

            def revoke() -> None:
                for t in tokens:
                    try:
                        oauth.revoke(t)
                    except Exception:  # noqa: BLE001 - revocation is best effort
                        pass
                    break  # revoking the refresh token (or the access token) ends the whole grant
            if reason == "SIGNED_OUT":
                revoke()
            else:  # expiry found by the sweeper or another request: never block it on Google
                threading.Thread(target=revoke, name="ngm3d-revoke", daemon=True).start()
        log.info("session ended reason=%s had_model=%s", reason, s.model is not None)

    def renew_token(self, s: Session, force: bool = False) -> tuple[str, float]:
        """A valid access token for the session: renewed with the refresh token (server memory only)
        when it expires within 5 minutes. Without a refresh token the user signs in again - the
        session's model is kept for the same account."""
        with s.refresh_lock:
            auth = s.auth or {}
            exp = float(auth.get("expires_at", 0))
            if auth.get("access_token") and not force and exp - time.time() > 300:
                return auth["access_token"], exp
            rt = auth.get("refresh_token")
            if not rt or self.oauth is None:
                if auth.get("access_token") and exp - time.time() > 60:
                    return auth["access_token"], exp
                s.auth = None
                raise AuthError("AUTH_EXPIRED", "Google sign-in has expired. Sign in again with the same account: "
                                                "the loaded model is kept and the interrupted step continues.", 401)
            try:
                new = self.oauth.refresh(rt)
            except AuthError:
                s.auth = None
                log.info("token renewal failed")
                raise
            s.auth = {**auth, "access_token": new["access_token"], "expires_at": new["expires_at"],
                      "scope": new.get("scope") or auth.get("scope")}
            log.info("token renewed")
            return s.auth["access_token"], s.auth["expires_at"]

    def keep_context(self, s: Session, ctx: dict | None) -> None:
        """Store a session's terrain-retry context; the oldest other context is dropped when the
        server already holds the maximum (memory of a small instance)."""
        with self.contexts_lock:
            for sid in [k for k, v in self.contexts.items() if v is s]:
                self.contexts.pop(sid, None)
            s.terrain_ctx = ctx
            if ctx is None:
                return
            self.contexts[s.sid] = s
            while len(self.contexts) > max(0, self.cfg.max_terrain_contexts):
                _, old = self.contexts.popitem(last=False)
                if old is not s:
                    old.terrain_ctx = None
                    log.info("terrain context dropped (server limit)")
            if max(0, self.cfg.max_terrain_contexts) == 0:
                s.terrain_ctx = None

    @property
    def mode(self) -> str:
        return self.cfg.auth.mode

    def gate_identity(self, headers) -> str | None:
        a = self.cfg.auth
        if a.access_gate == "iap":
            return iap_identity(headers, a.iap_audience or "", self.iap_verifier)
        if a.access_gate == "codespaces":
            return a.codespace_user or "codespace-owner"
        return None

    def connector_for(self, s: Session) -> SourceConnector:
        if self.cfg.auth.shared_reader:  # v5.4: the signed-in (allowlisted) user reads through the service account
            if not s.user:
                raise AuthError("NOT_SIGNED_IN", "Sign in with Google to open the project.", 401)
            return self.connector_factory(s)
        if self.mode == "oauth":
            if not s.auth:
                if s.user:
                    raise AuthError("AUTH_EXPIRED", "Google sign-in has expired. Sign in again with the same account: "
                                                    "the loaded model is kept and the interrupted step continues.", 401)
                raise AuthError("NOT_SIGNED_IN", "Sign in with Google to read Drive folders.", 401)
            self.renew_token(s)
        return self.connector_factory(s)

    def token_step(self, s: Session) -> dict[str, Any]:
        """Step 1 of the connection test: the sign-in's token and scopes, as Google granted them at
        sign-in (no token value is shown, logged or sent anywhere)."""
        short = lambda scopes: sorted(x.rsplit("/", 1)[-1] for x in scopes)  # noqa: E731
        if self.mode == "service_account" or self.cfg.auth.shared_reader:
            scopes = config.system()["google_drive"]["scopes"]
            ok = scopes == [DRIVE_READONLY]
            return {"key": "token", "status": "OK" if ok else "FAILED", "scopes": short(scopes),
                    "detail": f"service account (shared reader for signed-in users); scopes {', '.join(short(scopes))}"}
        if self.mode == "oauth":
            auth = s.auth or {}
            scopes = set(auth.get("scope") or [])
            left = float(auth.get("expires_at", 0)) - time.time()
            problems = ([] if DRIVE_READONLY in scopes else ["drive.readonly was not granted"]) + (
                ["a write scope was granted"] if scopes & WRITE_SCOPES else []) + (
                ["the token has expired"] if left <= 60 else [])
            return {"key": "token", "status": "FAILED" if problems else "OK", "scopes": short(scopes),
                    "expires_in_s": max(0, int(left)),
                    "detail": f"Google OAuth access token; scopes {', '.join(short(scopes)) or '-'}; expires in "
                              f"{max(0, int(left // 60))} min" + (f" - {'; '.join(problems)}" if problems else "")}
        if self.mode == "service_account":
            scopes = config.system()["google_drive"]["scopes"]
            ok = scopes == [DRIVE_READONLY]
            return {"key": "token", "status": "OK" if ok else "FAILED", "scopes": short(scopes),
                    "detail": f"service account; scopes {', '.join(short(scopes))}"}
        return {"key": "token", "status": "SKIPPED", "scopes": [], "detail": "demo mode - no Google sign-in"}


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, app: App):
        super().__init__(addr, Handler)
        self.app = app

    def server_close(self) -> None:
        super().server_close()
        self.app.store.stop()
        self.app.memory.stop()


class Handler(BaseHTTPRequestHandler):
    server_version = "ngm3d"
    sys_version = ""

    # ------------------------------------------------------------------ plumbing
    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # no access log: paths/queries may identify data
        pass

    def _secure(self) -> bool:
        return self.app.cfg.auth.https or (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"

    def _cookie_sid(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except CookieError:
            return None
        m = jar.get(COOKIE)
        return m.value if m else None

    def _cookie_header(self, sid: str | None) -> str:
        flags = "; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if self._secure() else "")
        return f"{COOKIE}={sid}{flags}" if sid else f"{COOKIE}=; Max-Age=0{flags}"

    def _send(self, code: int, body: bytes, ctype: str, cache: str = NO_STORE,
              headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if cache == NO_STORE:
            self.send_header("Pragma", "no-cache")
        for k, v in SECURITY_HEADERS.items():
            if k not in (headers or {}):  # v4.9: the page may carry its own CSP / referrer policy
                self.send_header(k, v)
        if self._secure():
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        if self._set_cookie is not None:
            self.send_header("Set-Cookie", self._cookie_header(self._set_cookie or None))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, data: Any) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self._send(302, b"", "text/plain; charset=utf-8", headers={"Location": location})

    def _static(self, name: str, versioned: bool = False) -> None:
        target = (STATIC_DIR / name).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            return self._json(404, {"error": "not found"})
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}.get(target.suffix,
                                                                               "application/octet-stream")
        body = target.read_bytes()
        extra: dict[str, str] | None = None
        if target.suffix == ".html":
            # every script / stylesheet URL carries its content hash: a new deployment is never mixed
            # with an older cached file (v4.3 showed the raw key "drive_test" for that reason)
            body = _versioned_assets(body)
            cache = NO_STORE
            if self.app.cfg.maps.get("key"):
                # v4.9: Google Maps - a nonce-based CSP for this response, and the page's origin (never its path)
                # sent with requests to Google so the browser key's website restriction can be checked
                nonce = secrets.token_urlsafe(18)
                body = _SCRIPT_TAG.sub(b'<script nonce="' + nonce.encode() + b'"', body)
                extra = {"Content-Security-Policy": maps_csp(nonce),
                         "Referrer-Policy": "strict-origin-when-cross-origin"}
        else:
            cache = "private, max-age=31536000, immutable" if versioned else "no-cache"
        self._send(200, body, ctype, cache, headers=extra)

    # ------------------------------------------------------------------ sessions
    def _session(self, create: bool = False, touch: bool = True) -> Session | None:
        app = self.app
        s = app.store.get(self._cookie_sid(), touch=touch)
        if app.mode == "service_account":
            ident = app.gate_identity(self.headers)
            if ident is None:
                raise AuthError("ACCESS_GATE", "Access to this dashboard is controlled by the platform sign-in; "
                                               "the request carried no valid identity.", 401)
            if s is not None and s.user != ident:  # a cookie never crosses users
                app.store.destroy(s)
                s = None
            if s is None and create:
                s = app.store.create()
                s.user = ident
                self._set_cookie = s.sid
            return s
        if s is None and create:
            s = app.store.create()
            if app.mode == "demo":
                s.user = "demo-user"
            self._set_cookie = s.sid
        return s

    def _require_session(self) -> Session:
        s = self._session(create=self.app.mode != "oauth")
        if s is None or not s.authenticated:
            raise AuthError("NOT_SIGNED_IN", "Sign in with Google to use the dashboard.", 401)
        return s

    # ------------------------------------------------------------------ GET
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        self._set_cookie: str | None = None
        url = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(url.path)
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):], versioned=url.query.startswith("v="))
            if path == "/vendor/plotly.min.js":
                p = plotly_js_path()
                if not p:
                    return self._json(404, {"error": "plotly not installed"})
                return self._send(200, p.read_bytes(), "text/javascript; charset=utf-8", "private, max-age=86400")
            if path == "/healthz":  # liveness + terrain runtime capability (versions and drivers only)
                from ..terrain import capability

                from ..terrain.repository import repository_urls

                cfg = self.app.cfg
                return self._json(200, {"ok": True, "template": TEMPLATE_ID, "engine_version": config.engine_version(),
                                        "terrain": capability.startup(),
                                        "terrain_in_process": capability.in_process(),
                                        # v4.7: process start (a restart loses every session: memory only),
                                        # session policy, and how many DEM repository links are set (count only)
                                        "server": self._server_info(),
                                        "sessions": {"idle_minutes": round(cfg.idle_seconds / 60),
                                                     "max_hours": round(cfg.max_age_seconds / 3600, 2),
                                                     "persistent": False},
                                        "dem_repositories_configured": len(repository_urls()),
                                        # whether the optional Google map can work (never the key; v5.0: off
                                        # unless enabled), whether project rasters are read (v5.0: on by
                                        # default) and whether one Generate runs every step (v5.0)
                                        "maps": {"configured": bool(cfg.maps.get("key")),
                                                 "enabled": bool(cfg.maps.get("enabled")),
                                                 "map_id": bool(cfg.maps.get("map_id"))},
                                        "drive_access": "service_account" if (self.app.mode == "service_account"
                                                                              or cfg.auth.shared_reader) else "user",
                                        "raster_terrain": config.raster_terrain(),
                                        "legacy_raster_terrain": config.raster_terrain(),
                                        "auto_continue": config.auto_settings()["enabled"],
                                        "memory": self._memory_health()})
            if path == "/auth/login":
                return self._login()
            if path == "/auth/callback":
                return self._callback({k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()})
            if path.startswith("/api/"):
                self._query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                return self._api_get(path[len("/api/"):])
            return self._json(404, {"error": "not found"})
        except AuthError as exc:
            return self._json(exc.http_status, {"error": exc.message, "error_code": exc.code})
        except SessionLimitError as exc:
            return self._json(503, {"error": str(exc), "error_code": "SESSION_LIMIT"})
        except Exception as exc:
            return self._internal_error(exc)

    def _api_get(self, name: str) -> None:
        if name == "session":
            sid = self._cookie_sid()
            s = self._session(create=self.app.mode != "oauth")
            info = self._session_info(s)
            if sid and (s is None or s.sid != sid):  # the browser's session is gone: say why (never guessed)
                info["session_lost"] = self.app.store.end_reason(sid)
            return self._json(200, info)
        if name == "heartbeat":  # keep-alive: reads the session without renewing its idle timeout
            sid = self._cookie_sid()
            s = self._session(touch=False)
            out = {"alive": bool(s and s.authenticated), "server": self._server_info(),
                   "timing": self._timing(s) if s and s.authenticated else None,
                   "busy": bool(s and s.busy.locked())}
            if sid and s is None:
                out["session_lost"] = self.app.store.end_reason(sid)
            return self._json(200, out)
        s = self._require_session()
        if name == "maps-config":
            return self._json(200, self._maps_config(s))
        if name == "progress":
            p = dict(s.progress or {"running": False})
            p["model_version"] = s.model_version
            if s.run_stages is not None:  # v5.2: the eight stages as the backend runs them
                p["run_stages"] = s.run_stages.snapshot()
            if s.job:
                p["job"] = {k: s.job.get(k) for k in ("id", "state", "phase", "http_status")}
            return self._json(200, p)
        if name == "job":
            job = s.job
            if not job:
                return self._json(404, {"error": "No job in this session.", "error_code": "NO_JOB"})
            if job.get("state") != "done":
                return self._json(202, {"id": job.get("id"), "state": job.get("state"), "phase": job.get("phase")})
            if time.time() - float(job.get("finished") or 0) > self.app.cfg.job_result_seconds:
                s.job = None  # an answer nobody collected is not kept
                return self._json(410, {"error": "The job result has expired.", "error_code": "JOB_EXPIRED"})
            return self._json(200, {"id": job.get("id"), "state": "done", "http_status": job.get("http_status"),
                                    "result": job.get("result")})
        if name == "ip":  # v5.4
            return self._json(200, ip_service.public(s))
        if name == "ip_grid":
            code, out = ip_service.grid_gz(s, getattr(self, "_query", {}) or {})
            return self._send(code, out, "application/gzip") if isinstance(out, bytes) else self._json(code, out)
        m = s.model
        if name == "schema":
            return self._json(200, (m.schema if m else None) or {"needs_confirmation": False, "items": []})
        if m is None:
            return self._json(404, {"error": "No dataset is loaded in this session.", "error_code": "NO_MODEL"})
        if name == "model":
            return self._send(200, m.payload_gz, "application/gzip")
        if name == "model_config":
            return self._json(200, m.model_config)
        if name == "qaqc":
            return self._json(200, m.qaqc_report)
        if name == "manifest":
            return self._json(200, m.manifest)
        if name == "report":
            return self._send(200, m.report_md.encode(), "text/markdown; charset=utf-8")
        if name == "audit":
            return self._json(200, {"summary": {k: m.summary.get(k) for k in AUDIT_KEYS}, "holes": m.audit})
        if name == "discovery":
            return self._json(200, m.discovery)
        if name == "terrain_report":
            return self._json(200, m.terrain_report)
        if name == "map":
            return self._json(200, self._map(s, m))
        if name == "terrain":
            if not m.terrain_gz:
                return self._json(404, {"error": "No terrain was built for this dataset.", "error_code": "NO_TERRAIN",
                                        "terrain_status": m.terrain_report.get("status")})
            return self._send(200, m.terrain_gz, "application/gzip")
        return self._json(404, {"error": "not found"})

    def _session_info(self, s: Session | None) -> dict[str, Any]:
        app = self.app
        return {"auth_mode": app.mode, "authenticated": bool(s and s.authenticated),
                # v5.4: whose Drive access reads the data - each user's own or the shared service account
                "drive_access": "service_account" if app.mode == "service_account" or app.cfg.auth.shared_reader
                else ("user" if app.mode == "oauth" else None),
                "user": s.user if s and s.authenticated else None,
                "demo": app.mode == "demo", "demo_sources": app.demo_sources if app.mode == "demo" else [],
                "busy": bool(s and s.busy.locked()), "model": self._model_info(s),
                # v4.5: an import that stopped reading before any model existed can be continued
                "pending_files_waiting": files_waiting(s.pending_ctx) if s and s.pending_ctx else 0,
                "request": ({k: (s.request or {}).get(k) for k in ("source_url", "holes", "project_name")}
                            if s and s.request else None),
                "mapping": (s.request or {}).get("mapping") if s and s.request else None,
                "idle_timeout_s": int(app.cfg.idle_seconds), "engine_version": config.engine_version(),
                "template": TEMPLATE_ID,
                # v4.7 session lifetime, server process, interrupted action, early CRS / DEM check
                "timing": self._timing(s) if s and s.authenticated else None, "server": self._server_info(),
                "resume": ({k: s.resume.get(k) for k in ("kind", "area")} if s and s.resume else None),
                "pending_crs": ({"epsg": s.pending_crs.get("epsg")} if s and s.pending_crs else None),
                "early": s.early if s else None,
                # v5.3: the deployment's default project link, for signed-in users only (never to anonymous pages)
                "default_source": config.default_source() if s and s.authenticated else None,
                "default_source_set": bool(config.default_source())}

    def _timing(self, s: Session) -> dict[str, Any]:
        app = self.app
        t = app.store.remaining(s)
        auth = s.auth or {}
        return {**t, "idle_timeout_s": int(app.cfg.idle_seconds), "max_lifetime_s": int(app.cfg.max_age_seconds),
                "warn_before_s": int(app.cfg.warn_seconds), "heartbeat_s": int(app.cfg.heartbeat_seconds),
                "warn": t["expires_in_s"] <= app.cfg.warn_seconds,
                "google": None if app.mode != "oauth" else {
                    "renewable": bool(auth.get("refresh_token")),
                    "expires_in_s": max(0, int(float(auth.get("expires_at", 0)) - time.time())) if auth else 0}}

    def _server_info(self) -> dict[str, Any]:
        app = self.app
        m = app.memory.snapshot()
        return {"boot_id": app.boot_id, "uptime_s": int(time.time() - app.started_at),
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(app.started_at)),
                # v5.0: the deployed commit (short hash from the host's RENDER_GIT_COMMIT), so a deployment is
                # verified rather than inferred from a restart time; None elsewhere
                "commit": _deployed_commit(),
                # v4.8: memory state of the instance (numbers only) - the page tells "memory budget" apart
                # from a restart, an expired session and a Google sign-in
                "memory": {k: m.get(k) for k in ("state", "used_mb", "soft_mb", "hard_mb", "container_limit_mb")}}

    def _memory_health(self) -> dict[str, Any]:
        m = self.app.memory.snapshot()
        keys = ("state", "used_mb", "process_rss_mb", "process_peak_mb", "container_mb", "container_usage_mb",
                "container_peak_mb", "container_limit_mb", "anon_mb", "file_cache_mb", "oom_kills", "source", "budget_source",
                "target_mb", "soft_mb", "hard_mb", "peak_since_start_mb", "running_jobs")
        return {k: m.get(k) for k in keys}

    def _maps_config(self, s: Session) -> dict[str, Any]:
        """v4.9: what the page needs to load Google Maps in the browser. The browser key is meant to be public
        (restricted to this website by the key's HTTP-referrer restriction) but is served to signed-in users only."""
        mp = self.app.cfg.maps
        return {"configured": bool(mp.get("key")), "key": mp.get("key") or None, "map_id": mp.get("map_id") or None,
                "version": mp.get("version") or "weekly", "elevation": bool(mp.get("elevation")),
                "maps3d": bool(mp.get("maps3d")), "consent": _consent_ok(s),
                "raster_terrain": config.raster_terrain(), "legacy_raster_terrain": config.raster_terrain()}

    @staticmethod
    def _map(s: Session, m: ModelResult) -> dict[str, Any]:
        """v4.9: the model's collars in WGS84 (pyproj) and the surface projection of each trace - computed here,
        sent only to this session's page; no Google service is called by the server."""
        crs = (m.geo_context or {}).get("crs") or {}
        key = (crs.get("epsg"), crs.get("status"), m.processed_at)
        cached = getattr(m, "_map_cache", None)
        if cached is not None and cached[0] == key:
            out = cached[1]
        else:
            out = map_payload(m.geo_context or {}, crs)
            m._map_cache = (key, out)  # type: ignore[attr-defined] - small (collars + decimated traces)
        return {**out, "consent": _consent_ok(s), "model_version": s.model_version}

    @staticmethod
    def _model_info(s: Session | None) -> dict[str, Any] | None:
        m = s.model if s else None
        if m is None:
            return None
        return {"status": m.status, "message": m.message, "project_name": m.project_name,
                "source": {k: m.source.get(k) for k in ("name", "url", "id", "type")},
                "processed_at": m.processed_at, "summary": m.summary,
                "schema_pending": sum(1 for i in m.schema.get("items", []) if i.get("blocking")),
                "synthetic": m.source.get("type") == "memory_fixture", "timings": m.timings,
                "phase": m.phase, "model_version": s.model_version if s else 0,
                "diagnostic_id": (m.diagnostic or {}).get("id"),
                # terrain can be retried / loaded for another area without re-reading the drillholes
                "terrain_retry": bool(getattr(s, "terrain_ctx", None)) and m.phase == "complete",
                # v4.9: the collar CRS of this model (the map needs an EPSG code) and whether it can be rebuilt
                # from session memory (CRS confirmation without re-reading Drive)
                "crs": {k: ((m.geo_context or {}).get("crs") or {}).get(k) for k in ("status", "epsg", "text")},
                "rebuild": bool(getattr(s, "terrain_ctx", None)) and m.phase == "complete",
                # v4.5: selected files not read yet (time / memory budget) that Continue processing reads
                "files_waiting": files_waiting(getattr(s, "terrain_ctx", None)) if m.phase == "complete" else 0}

    # ------------------------------------------------------------------ OAuth
    def _login(self) -> None:
        if self.app.mode != "oauth" or not self.app.oauth:
            return self._redirect("/")
        s = self._session(create=True)
        url, pending = self.app.oauth.begin()
        s.oauth_pending = pending
        return self._redirect(url)

    def _callback(self, params: dict[str, str]) -> None:
        app = self.app
        if app.mode != "oauth" or not app.oauth:
            return self._redirect("/")
        s = self._session()
        try:
            info = app.oauth.complete(s.oauth_pending if s else None, params)
        except AuthError as exc:
            if s is not None:
                s.oauth_pending = None
            log.info("sign-in refused code=%s", exc.code)
            return self._redirect(f"/#auth_error={exc.code}")
        s.oauth_pending = None
        email = info["email"]
        auth = {k: info[k] for k in ("access_token", "expires_at", "scope", "refresh_token") if k in info}
        recovered = "none"
        if s.user and s.user == email:
            recovered = "same_session" if (s.model is not None or s.pending_ctx is not None) else "none"
        else:
            # another account (or nobody) used this browser session before: nothing of it is carried over
            s.clear_data()
            if s.user is None:
                # v4.7: the same account's session from before (browser closed, cookie lost) - found only
                # after Google verified this account and the allowlist accepted it again
                other = next((o for o in app.store.sessions_of(email)
                              if o is not s and (o.model is not None or o.pending_ctx is not None)), None)
                if other is not None:
                    app.store.discard(s)
                    s.wipe()
                    s = other
                    recovered = "earlier_session"
        s.user = email
        s.auth = auth
        app.store.signed_in(s)  # the maximum lifetime counts from this sign-in
        app.store.rotate(s)
        self._set_cookie = s.sid
        log.info("sign-in ok recovered=%s renewable=%s", recovered, bool(auth.get("refresh_token")))
        return self._redirect("/#recovered" if recovered != "none" else "/")

    # ------------------------------------------------------------------ POST
    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin:
            host = self.headers.get("Host") or ""
            allowed = {f"http://{host}", f"https://{host}"}
            if self.app.cfg.auth.public_url:
                p = urllib.parse.urlsplit(self.app.cfg.auth.public_url)
                allowed.add(f"{p.scheme}://{p.netloc}")
            if origin not in allowed:
                return False
        site = self.headers.get("Sec-Fetch-Site")
        return not site or site in ("same-origin", "none")

    def do_POST(self) -> None:
        self._set_cookie = None
        path = urllib.parse.urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > self.app.cfg.max_body:
            self.close_connection = True
            if 0 < length <= 4 * self.app.cfg.max_body:  # drain a bounded body so the client sees the 413
                self.rfile.read(length)
            return self._json(413, {"error": "request too large"})
        # Read the bounded body before answering, also when rejecting: closing a socket with
        # unread data makes some clients see a connection reset instead of the response.
        raw = self.rfile.read(length) if length else b""
        if (self.headers.get("X-NGM-Request") != "1"
                or not (self.headers.get("Content-Type") or "").startswith("application/json")
                or not self._origin_ok()):
            return self._json(403, {"error": "request refused (missing request header or cross-site origin)",
                                    "error_code": "CSRF"})
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "invalid JSON"})
        try:
            if path == "/api/logout":
                return self._logout()
            s = self._require_session()
            if path == "/api/activity":  # the user is working in the page (renews the idle timeout)
                return self._json(200, {"ok": True, "timing": self._timing(s)})
            if path == "/api/crs":
                return self._confirm_crs(s, body)
            if path == "/api/map-consent":
                return self._map_consent(s, body)
            if path == "/api/client-error":
                return self._client_error(s, body)
            if path == "/api/resume":
                r = s.resume
                if not r:
                    return self._json(409, {"ok": False, "error_code": "NOTHING_TO_RESUME",
                                            "message": "No interrupted step is waiting in this session."})
                kind = r.get("kind")
                if kind == "terrain" and not config.raster_terrain():
                    kind = "crs" if r.get("crs") else None  # v4.9: nothing of a raster retry is resumed
                if kind in ("terrain", "crs") and getattr(s, "terrain_ctx", None):
                    s.resume = None
                    return self._run_job(s, dict(s.request or {}), refresh=False, background=body.get("async") is True,
                                         kind=kind, area=r.get("area"), crs=r.get("crs"), dem=r.get("dem"))
                if r.get("kind") == "continue" and (getattr(s, "terrain_ctx", None) or s.pending_ctx):
                    s.resume = None
                    req = dict((s.pending_request if s.pending_ctx else s.request) or {})
                    return self._run_job(s, req, refresh=False, background=body.get("async") is True, kind="continue")
                s.resume = None
                return self._json(409, {"ok": False, "error_code": "NO_SESSION_CONTEXT",
                                        "message": "The interrupted step can no longer be resumed (its context is not "
                                                   "held in server memory any more). Generate the model again."})
            if path == "/api/process":
                try:
                    req = self._process_request(body, s)
                except (ValueError, InvalidSourceURL) as exc:
                    return self._json(400, {"ok": False, "error_code": "INVALID_INPUT", "error": str(exc),
                                            "message": str(exc)})
                return self._run_job(s, req, refresh=False, background=body.get("async") is True)
            if path == "/api/refresh":
                if not s.request:
                    return self._json(409, {"ok": False, "error_code": "NOTHING_LOADED",
                                            "message": "No dataset is loaded; generate a model first."})
                return self._run_job(s, dict(s.request), refresh=True, background=body.get("async") is True)
            if path == "/api/drive-test":
                return self._drive_test(body, s)
            if path == "/api/ip":  # v5.4 IP 3D inversion grids
                code, out = ip_service.start(self.app, s, body)
                return self._json(code, out)
            if path == "/api/terrain":
                if not s.model or not s.model.ok:
                    return self._json(409, {"ok": False, "error_code": "NOTHING_LOADED",
                                            "message": "No drillhole model is loaded; generate a model first."})
                if not getattr(s, "terrain_ctx", None):
                    return self._json(409, {"ok": False, "error_code": "NO_TERRAIN_CONTEXT",
                                            "message": "The drillhole context of this model is no longer held in "
                                                       "server memory (server limit or restart). Generate the model "
                                                       "again to load terrain."})
                area = _clean(body.get("area"), 200) or None
                # v4.6: collar CRS confirmed by the signed-in user / DEM chosen for an ambiguous project match
                extra: dict[str, Any] = {}
                if body.get("crs_epsg") not in (None, ""):
                    try:
                        crs = sanitize_mapping({"crs": {"epsg": body.get("crs_epsg")}}, s.user or "")["crs"]
                    except ValueError as exc:
                        return self._json(400, {"ok": False, "error_code": "INVALID_INPUT", "message": str(exc)})
                    extra["crs"] = crs
                dem = _clean(body.get("dem"), 200)
                if dem:
                    if not re.fullmatch(r"[A-Za-z0-9_\-]{5,200}", dem):
                        return self._json(400, {"ok": False, "error_code": "INVALID_INPUT",
                                                "message": "invalid DEM file reference"})
                    extra["dem"] = dem
                if extra.get("crs"):
                    s.pending_crs = None  # applied by this terrain run
                if not config.raster_terrain():
                    if extra.get("crs"):  # v4.9: a CRS confirmation rebuilds the model; no raster is read
                        return self._run_job(s, dict(s.request or {}), refresh=False,
                                             background=body.get("async") is True, kind="crs", crs=extra["crs"])
                    return self._json(409, {"ok": False, "error_code": "LEGACY_TERRAIN_DISABLED",
                                            "message": "Project DEM / orthophoto files are not read in this version: "
                                                       "the geographical view is Google Maps in the browser."})
                return self._run_job(s, dict(s.request or {}), refresh=False, background=body.get("async") is True,
                                     kind="terrain", area=area, **extra)
            if path == "/api/continue":  # v4.5: read the files the last run did not reach, nothing twice
                if getattr(s, "pending_ctx", None) and files_waiting(s.pending_ctx):
                    # the last import stopped reading before any model existed (READ_INCOMPLETE)
                    return self._run_job(s, dict(s.pending_request or {}), refresh=False,
                                         background=body.get("async") is True, kind="continue")
                if not s.model or not s.model.ok:
                    return self._json(409, {"ok": False, "error_code": "NOTHING_LOADED",
                                            "message": "No drillhole model is loaded; generate a model first."})
                if not getattr(s, "terrain_ctx", None):
                    return self._json(409, {"ok": False, "error_code": "NO_SESSION_CONTEXT",
                                            "message": "The processing context of this model is no longer held in "
                                                       "server memory (server limit or restart). Generate the model "
                                                       "again."})
                if not files_waiting(s.terrain_ctx):
                    return self._json(409, {"ok": False, "error_code": "NOTHING_TO_CONTINUE",
                                            "message": "Every selected file of this model was already read."})
                return self._run_job(s, dict(s.request or {}), refresh=False, background=body.get("async") is True,
                                     kind="continue")
            if path == "/api/cancel":
                running = s.busy.locked()
                s.cancel_requested = running
                log.info("cancel requested running=%s", running)
                return self._json(200, {"ok": True, "running": running})
            if path == "/api/clear":
                s.clear_data()
                log.info("session cleared")
                return self._json(200, {"ok": True})
            return self._json(404, {"error": "not found"})
        except AuthError as exc:
            return self._json(exc.http_status, {"ok": False, "error": exc.message, "message": exc.message,
                                                "error_code": exc.code})
        except SessionLimitError as exc:
            return self._json(503, {"ok": False, "error": str(exc), "message": str(exc),
                                    "error_code": "SESSION_LIMIT"})
        except Exception as exc:
            return self._internal_error(exc)

    def _logout(self) -> None:
        app = self.app
        s = app.store.get(self._cookie_sid())
        if s is not None:
            app.store.destroy(s, "SIGNED_OUT")  # tokens revoked, terrain context released, data dropped
        self._set_cookie = ""  # expire the cookie
        log.info("signed out")
        return self._json(200, {"ok": True})

    def _process_request(self, body: dict, s: Session) -> dict[str, Any]:
        url = _clean(body.get("source_url"), 2000)
        parse_drive_url(url)  # raises InvalidSourceURL with a readable message
        mapping = body.get("mapping")
        ds = body.get("datasets")
        if ds is not None and (not isinstance(ds, list) or len(ds) > 10):
            raise ValueError("datasets must be a list")
        extra = [d for d in (ds or []) if isinstance(d, str) and (d in DATASETS or d == "equivalent_exports")]
        return {"source_url": url, "holes": parse_holes(body.get("holes")),
                "project_name": _clean(body.get("project_name"), 120) or None,
                "mapping": sanitize_mapping(mapping, s.user or "") if mapping else None,
                "datasets": sorted(set(["actual"] + extra)) if extra else None}

    def _confirm_crs(self, s: Session, body: dict) -> None:
        """v4.7: the collar CRS confirmed by the signed-in user (session only, never written to Drive).
        While an import runs it is applied before the model is normalised or, at the latest, before
        terrain; with a loaded model terrain is re-run from session memory (no drillhole file re-read)."""
        try:
            crs = sanitize_mapping({"crs": {"epsg": body.get("crs_epsg")}}, s.user or "")["crs"]
        except (ValueError, KeyError, TypeError) as exc:
            return self._json(400, {"ok": False, "error_code": "INVALID_INPUT", "message": str(exc) or "invalid EPSG"})
        if not crs or not crs.get("epsg"):
            return self._json(400, {"ok": False, "error_code": "INVALID_INPUT", "message": "an EPSG code is required"})
        if s.busy.locked():
            s.pending_crs = crs
            log.info("crs confirmed during job")
            return self._json(200, {"ok": True, "applied": "PENDING_IN_RUNNING_IMPORT",
                                    "message": f"EPSG:{crs['epsg']} is applied to the import that is running."})
        if s.model is not None and s.model.ok and getattr(s, "terrain_ctx", None):
            s.pending_crs = None
            # v4.9: the loaded model is rebuilt from session memory with the confirmed CRS (no Drive read; with the
            # legacy raster workflow on, terrain is retried as before)
            kind = "terrain" if config.raster_terrain() else "crs"
            return self._run_job(s, dict(s.request or {}), refresh=False, background=body.get("async") is True,
                                 kind=kind, area=_clean(body.get("area"), 200) or None, crs=crs)
        s.pending_crs = crs
        log.info("crs confirmed applied=PENDING_NEXT_IMPORT model=%s", s.model is not None)
        return self._json(200, {"ok": True, "applied": "PENDING_NEXT_IMPORT",
                                "message": f"EPSG:{crs['epsg']} will be applied to the next import in this session"
                                           + (" (the loaded model's processing context is no longer held in server "
                                              "memory: generate the model again to apply it)." if s.model else ".")})

    def _map_consent(self, s: Session, body: dict) -> None:
        """v4.9: the signed-in user confirms that showing this project's location on Google Maps is authorised
        (memory only, for the loaded model's source; a different project asks again)."""
        if s.model is None or not s.model.ok:
            return self._json(409, {"ok": False, "error_code": "NOTHING_LOADED",
                                    "message": "No drillhole model is loaded."})
        given = body.get("given") is True
        s.map_consent = _consent_key(s.model) if given else None
        log.info("map consent given=%s", given)
        return self._json(200, {"ok": True, "consent": given})

    def _client_error(self, s: Session, body: dict) -> None:
        """v4.9: the page reports which step of loading or drawing the model failed (fixed tokens only: stage,
        kind, endpoint, HTTP status, exception class) - one log line, no message text, no data."""
        if s.client_errors >= 50:
            return self._json(429, {"ok": False, "error_code": "RATE_LIMITED"})
        s.client_errors += 1
        fields = {}
        for k in ("stage", "kind", "endpoint", "exception", "code"):
            v = str(body.get(k) or "")
            pattern = _CLIENT_ENDPOINT if k == "endpoint" else _CLIENT_TOKEN
            fields[k] = (v if pattern.match(v) else "invalid") if v and v != "-" else "-"
        try:
            http = int(body.get("http_status") or 0)
        except (TypeError, ValueError):
            http = 0
        diag = secrets.token_hex(4)
        log.warning("client error diag=%s stage=%s kind=%s endpoint=%s http=%s exception=%s code=%s model_version=%s "
                    "boot=%s", diag, fields["stage"], fields["kind"], fields["endpoint"], http, fields["exception"],
                    fields["code"], s.model_version, self.app.boot_id)
        return self._json(200, {"ok": True, "diagnostic_id": diag})

    def _drive_test(self, body: dict, s: Session) -> None:
        """Google Drive connection test for the signed-in user (connectors/drive_check.py). Bounded,
        metadata plus one small partial read in memory; nothing is stored."""
        from ..connectors.drive_check import connection_test
        from ..connectors.gdrive import GoogleDriveConnector

        app = self.app
        url = _clean(body.get("source_url"), 2000)
        try:
            parse_drive_url(url)
        except InvalidSourceURL as exc:
            return self._json(400, {"ok": False, "error_code": "INVALID_INPUT", "message": str(exc)})
        app.connector_for(s)  # signed in and not expired (raises AuthError -> 401)
        con = app.probe_factory(s)
        if not isinstance(con, GoogleDriveConnector):
            return self._json(400, {"ok": False, "error_code": "NOT_AVAILABLE",
                                    "message": "The Google Drive connection test needs a Google Drive source "
                                               "(Google sign-in); it is not available in demo mode."})
        with app.testing_lock:
            if s.sid in app.testing:
                return self._json(409, {"ok": False, "error_code": "BUSY",
                                        "message": "A connection test is already running in this session."})
            app.testing.add(s.sid)
        try:
            report = connection_test(con, url, token=app.token_step(s), diag_id=secrets.token_hex(4))
        finally:
            with app.testing_lock:
                app.testing.discard(s.sid)
        return self._json(200, {"ok": True, **report})

    def _run_job(self, s: Session, req: dict[str, Any], refresh: bool, background: bool = False,
                 kind: str = "import", area: str | None = None, crs: dict | None = None,
                 dem: str | None = None) -> None:
        app = self.app
        if not s.busy.acquire(blocking=False):
            return self._json(409, {"ok": False, "error_code": "BUSY",
                                    "message": "A dataset is already being processed in this session."})
        handed_off = False
        try:
            try:
                # v4.9: a CRS rebuild without raster terrain reads nothing from Google Drive (session memory only)
                connector = (_Offline() if kind == "crs" and not config.raster_terrain()  # type: ignore[assignment]
                             else app.connector_for(s))
            except AuthError as exc:
                if exc.code == "AUTH_EXPIRED" and kind in ("terrain", "continue", "crs"):
                    s.resume = {"kind": kind, "area": area, "crs": crs, "dem": dem}
                raise
            if not app.jobs.acquire(blocking=False):
                return self._json(429, {"ok": False, "error_code": "SERVER_BUSY",
                                        "message": "The server is processing other datasets. Retry in a minute."})
            # v4.8: a job starts only with its estimated memory under the budget (never merely because
            # current use is below the limit); the session and its model are unchanged when refused
            ctx = (s.pending_ctx if kind == "continue" and s.pending_ctx else getattr(s, "terrain_ctx", None))
            # v5.0: an area load onto the loaded model reads terrain only - the drillhole model is not rebuilt
            light = kind == "terrain" and area_reuse(ctx, area, crs, dem, s.model)
            need = memwatch.job_need_mb("terrain_area" if light else kind,
                                        context_rows(ctx) if kind != "import" else 0)
            decision = memwatch.admit(need, f"{kind}_job")
            if not decision["ok"]:
                app.jobs.release()
                log.warning("job refused code=MEMORY_BUDGET kind=%s need_mb=%s used_mb=%s soft_mb=%s hard_mb=%s",
                            kind, decision["need_mb"], decision["used_mb"], decision["soft_mb"], decision["hard_mb"])
                if kind in ("terrain", "continue", "crs"):
                    s.resume = {"kind": kind, "area": area, "crs": crs, "dem": dem}
                return self._json(503, {"ok": False, "error_code": "MEMORY_BUDGET", "memory": decision,
                                        "message": memwatch.describe(decision), "model": Handler._model_info(s)})
            job = Job(app, s, req, refresh, connector, background, kind=kind, area=area, crs=crs, dem=dem)
            if background:
                threading.Thread(target=job.run_detached, name="ngm3d-job", daemon=True).start()
                handed_off = True  # the job thread releases the session and the job slot
                return self._json(202, {"ok": True, "accepted": True, "job_id": job.id,
                                        "message": "Processing started."})
            code, body = job.run()
            return self._json(code, body)
        except SourceAccessError as exc:
            return self._json(ERROR_HTTP.get(exc.code, 502), {"ok": False, "error_code": exc.code,
                                                              "message": scrub_secrets(exc.message)})
        finally:
            if not handed_off:
                s.busy.release()

    def _internal_error(self, exc: BaseException) -> None:
        """An unexpected error while answering a request: a JSON answer with a diagnostic ID (and one
        log line with the code location) instead of a dropped connection or a bare HTTP 500."""
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):  # the browser went away
            return None
        diag = secrets.token_hex(4)
        route = urllib.parse.urlsplit(self.path).path
        route = route if route.startswith(("/api/", "/auth/")) or route in ("/", "/healthz") else "other"
        log.error("request failed diag=%s method=%s route=%s exception=%s location=%s", diag, self.command, route,
                  type(exc).__name__, " <- ".join(reversed(code_location(exc))) or "-")
        try:
            return self._json(500, {"ok": False, "error_code": "INTERNAL_ERROR", "diagnostic": {
                "id": diag, "category": "internal", "stage": "request", "exception_type": type(exc).__name__,
                "resolution": RESOLUTIONS["internal"]},
                "message": f"Internal server error ({type(exc).__name__}, diagnostic ID {diag}). Nothing was "
                           "stored; the loaded model (if any) is unchanged."})
        except Exception:  # the connection is gone
            return None


class Job:
    """One processing run of a session: in the request (synchronous API) or in a background thread
    (the page polls GET /api/progress and reads GET /api/job). With a background job the drillhole
    model is stored in the session as soon as it exists; terrain is added when ready. A job stops
    at the next step when cancelled, when the session is cleared, or at the configured time limit.
    Everything it holds lives in the session's memory only."""

    def __init__(self, app: App, s: Session, req: dict[str, Any], refresh: bool, connector: SourceConnector,
                 background: bool, kind: str = "import", area: str | None = None, crs: dict | None = None,
                 dem: str | None = None):
        self.app, self.s, self.req, self.refresh, self.connector = app, s, req, refresh, connector
        self.background = background
        self.kind, self.area = kind, area
        self.crs, self.dem = crs, dem
        self.id = secrets.token_hex(6)
        self.gen = s.generation
        self.started = time.time()
        self.deadline = self.started + app.cfg.max_job_seconds
        # v5.0 one-click coordinator: a background import (Generate / Refresh) runs its follow-up steps itself -
        # the next batches of table files, a collar CRS confirmed meanwhile, an unfinished terrain stage
        self.auto_cfg = config.auto_settings()
        self.auto_on = bool(self.auto_cfg["enabled"] and background and kind == "import")
        self.run_deadline = self.started + 60 * float(self.auto_cfg["run_minutes"])
        self.auto: dict[str, Any] = {"enabled": self.auto_on, "steps": [], "batches": 0, "terrain_retries": 0,
                                     "crs_steps": 0, "files_waiting": None, "stopped": None}
        self._last_waiting: int | None = None
        self.timed_out = False
        self.phase: str | None = None
        self.from_pending = False  # a Continue of an import that had no model yet
        if kind == "import":
            s.early = None  # the precheck of this import replaces the previous one
        self.applied_crs: dict[str, Any] | None = None  # v4.7: CRS confirmed during this run and applied
        self.memory_stopped = False  # v4.8: stopped at the memory budget's hard limit
        app.memory.job_started(self.id)
        # v5.2: the eight user-visible stages of this run (one tracker for every step of a one-click job)
        if kind == "import" or s.run_stages is None:
            s.run_stages = RunStages(memory=app.memory.snapshot)
        self.stages = s.run_stages
        if kind != "import":  # a step started from Advanced options: its own elapsed time, the check waits for it
            self.stages.t0 = self.started
            self.stages.wait("validation", "waiting for this step")
        if kind == "continue":
            self.stages.next_batch()
        self.previous_fp = s.model.manifest.get("fingerprint") if s.model else None
        s.cancel_requested = False
        s.job = {"id": self.id, "state": "running", "phase": None, "http_status": None, "result": None,
                 "started": self.started, "finished": None, "background": background, "kind": kind}
        self.progress({"import": STAGES[0], "continue": "read_tables", "crs": "qaqc_xyz"}.get(kind, "terrain_search"),
                      None)

    # ------------------------------------------------------------------ callbacks from the engine
    def current(self) -> bool:
        return self.s.generation == self.gen and self.app.store.alive(self.s)

    def progress(self, stage: str, detail: str | None) -> None:
        self.app.memory.job_stage(self.id, stage)
        if self.s.generation == self.gen:
            self.s.progress = {"running": True, "stage": stage, "detail": detail, "stages": list(STAGES),
                               "started": self.started, "job_id": self.id, "phase": self.phase,
                               "model_version": self.s.model_version, "kind": self.kind,
                               "early": self.s.early if self.kind == "import" else None,
                               "pending_crs": ({"epsg": self.s.pending_crs.get("epsg")} if self.s.pending_crs
                                               else None),
                               "auto": {k: self.auto[k] for k in ("enabled", "batches", "files_waiting")}
                               | {"step": len(self.auto["steps"]) + 1, "running_kind": self.kind}}

    def cancelled(self) -> bool:
        # the stages end inside the deadline on their own (engine.StageClock); this is the hard stop
        # for a single step that overruns it (e.g. one very slow download)
        if time.time() > self.deadline + self.app.cfg.hard_stop_grace_s:
            self.timed_out = True
            return True
        if self.app.memory.hard_reached(self.id):  # v4.8: stop before the instance is killed
            self.memory_stopped = True
            return True
        return self.s.cancel_requested or self.s.generation != self.gen

    def on_early(self, info: dict[str, Any]) -> None:
        """v4.7 DEM-first precheck: collar CRS evidence and repository DEM candidates, shown (with the
        EPSG input when needed) while pXRF is still being read."""
        if self.current():
            self.s.early = info
            self.s.progress = {**self.s.progress, "early": info}
            log.info("precheck crs=%s dem_candidates=%d", (info.get("crs") or {}).get("status"),
                     len(info.get("dem_candidates") or []))

    def crs_provider(self) -> dict[str, Any] | None:
        """The collar CRS the user confirmed while this import runs (None if not / not yet)."""
        if not self.current():
            return None
        crs = self.s.pending_crs
        if crs:
            self.applied_crs = crs
        return crs

    def on_model(self, res: ModelResult) -> None:
        """The drillhole + pXRF model, before terrain: shown at once (replaces the previous model)."""
        if not self.current():
            return
        res.release_tables()
        self.app.keep_context(self.s, None)  # the previous model's terrain context goes with it
        self.s.model, self.s.request = res, self.req
        self.s.model_version += 1
        self.phase = "drillholes"
        if self.s.job and self.s.job.get("id") == self.id:
            self.s.job["phase"] = "drillholes"
        self.s.progress = {**self.s.progress, "phase": "drillholes", "model_version": self.s.model_version}
        log.info("job phase=drillholes job=%s seconds=%.1f", self.id, time.time() - self.started)

    # ------------------------------------------------------------------ run
    def _step(self) -> ModelResult:
        """One engine step of this job (import, continue batch, terrain / CRS rebuild)."""
        if self.kind in ("terrain", "crs"):
            return terrain_update(self.connector, self.s.terrain_ctx, self.area, self.progress,
                                  cancelled=self.cancelled, deadline=self.deadline, crs=self.crs, dem=self.dem,
                                  crs_provider=self.crs_provider, model=self.s.model, stages=self.stages)
        if self.kind == "continue":
            pending = self.s.pending_ctx if self.s.pending_ctx and files_waiting(self.s.pending_ctx) else None
            self.from_pending = pending is not None
            return continue_update(self.connector, pending or self.s.terrain_ctx, self.progress,
                                   cancelled=self.cancelled, deadline=self.deadline, crs_provider=self.crs_provider,
                                   stages=self.stages)
        return process(self.connector, ProcessRequest(**self.req), self.progress, cancelled=self.cancelled,
                       on_model=self.on_model if self.background else None, deadline=self.deadline,
                       area=self.area, retain=self.app.cfg.max_terrain_contexts > 0,
                       on_early=self.on_early, crs_provider=self.crs_provider, stages=self.stages)

    def run(self) -> tuple[int, dict[str, Any]]:
        if not self.auto_on:
            try:
                result = self._step()
            finally:
                self.app.jobs.release()
                self.memory_peak = self.app.memory.job_finished(self.id)
                release_memory()  # freed run memory back to the OS before the next request
            code, body = self.finish(result)
            self._validate(body)
            return code, body
        # v5.0: one coordinated job - every step publishes its model at once (the page redraws it), releases
        # its temporary memory, and the next step starts only within the run's bounds
        last_ok: tuple[int, dict[str, Any]] | None = None
        try:
            result = self._step()
            code, body = self.finish(result, final=False)
            self._record(result, code)
            if result.ok:
                last_ok = (code, body)
            while True:
                nxt = self._next_step(result)
                if nxt is None:
                    break
                kind, extra = nxt
                result = self._follow(kind, extra)
                if result is None:  # not started (memory budget / sign-in): reason in self.auto["stopped"]
                    break
                code, body = self.finish(result, final=False)
                self._record(result, code)
                if result.ok:
                    last_ok = (code, body)
                elif not self._recoverable(result):
                    self.auto["stopped"] = {"reason": result.error_code or "FAILED", "kind": self.kind,
                                            "message": scrub_secrets(result.message)[:300],
                                            "diagnostic": (body.get("diagnostic") or {}).get("id")}
                    break
        finally:
            self.app.jobs.release()
            self.memory_peak = self.app.memory.job_finished(self.id)
            release_memory()
        if last_ok is not None and not body.get("ok"):
            code, body = last_ok  # a follow-up step that failed never hides the model the run produced
        return self._complete(code, body)

    @staticmethod
    def _recoverable(result: ModelResult) -> bool:
        """A step without a model that the next batch can still complete (read stage stopped first)."""
        return result.error_code == "READ_INCOMPLETE"

    def _record(self, result: ModelResult, code: int) -> None:
        self.auto["steps"].append({"kind": self.kind, "ok": result.ok, "code": result.error_code, "http": code,
                                   "seconds": round(time.time() - getattr(self, "_step_t0", self.started), 1)})

    def _next_step(self, result: ModelResult) -> tuple[str, dict[str, Any]] | None:
        """The next follow-up of this run, or None (the reason is recorded). Bounded: batches, terrain retries,
        CRS rebuilds, the run's time limit; a batch that read nothing new ends the run."""
        s, a, cfg = self.s, self.auto, self.auto_cfg

        def stop(reason: str) -> None:
            if a["stopped"] is None:
                a["stopped"] = {"reason": reason}
            return None
        if not self.current():
            return stop("SESSION_CLEARED")
        if s.cancel_requested:
            return stop("CANCELLED")
        if self.timed_out or self.memory_stopped:
            return stop("MEMORY_BUDGET" if self.memory_stopped else "TIME_LIMIT")
        if result.error_code == "AUTH_EXPIRED":
            return stop("AUTH_EXPIRED")
        pending = s.pending_ctx if s.pending_ctx and files_waiting(s.pending_ctx) else None
        loaded = s.terrain_ctx if (s.model is not None and s.model.ok and getattr(s, "terrain_ctx", None)) else None
        waiting = files_waiting(pending) if pending else files_waiting(loaded) if loaded else 0
        a["files_waiting"] = waiting
        steps: list[tuple[str, dict[str, Any]]] = []
        if waiting:
            if a["batches"] >= cfg["max_batches"]:
                return stop("MAX_BATCHES")
            if self._last_waiting is not None and waiting >= self._last_waiting:
                return stop("NO_PROGRESS")
            steps.append(("continue", {}))
        else:
            pc = s.pending_crs
            mcrs = (s.model.geo_context.get("crs") or {}) if s.model is not None and s.model.ok else {}
            if pc and pc.get("epsg") and mcrs.get("epsg") == pc.get("epsg"):
                s.pending_crs = pc = None  # the model already has exactly this CRS (stated or applied)
            if pc and pc.get("epsg") and loaded and mcrs.get("epsg") != pc.get("epsg") and a["crs_steps"] < 2:
                steps.append(("terrain" if config.raster_terrain() else "crs", {"crs": pc}))
            elif loaded and config.raster_terrain() and a["terrain_retries"] < cfg["terrain_retries"]:
                tr = s.model.terrain_report or {}
                inc = [k for k in (s.model.summary or {}).get("incomplete_stages") or [] if k in "DEF"]
                if tr.get("status") in ("NOT_STARTED", "PENDING", "FAILED") or inc:
                    steps.append(("terrain", {}))
        if not steps:
            return None
        if self.run_deadline - time.time() < cfg["min_step_s"]:
            return stop("RUN_TIME_LIMIT")
        kind, extra = steps[0]
        if kind == "continue":
            self._last_waiting = waiting
        return kind, extra

    def _follow(self, kind: str, extra: dict[str, Any]) -> ModelResult | None:
        """Start one follow-up step inside this job (same job ID, job slot and memory watch)."""
        s, a = self.s, self.auto
        ctx = s.pending_ctx if kind == "continue" and s.pending_ctx else getattr(s, "terrain_ctx", None)
        decision = memwatch.admit(memwatch.job_need_mb(kind, context_rows(ctx)), f"{kind}_job")
        if not decision["ok"]:  # the model so far stays; the step can be resumed from Advanced options
            s.resume = {"kind": kind, "area": None, "crs": extra.get("crs"), "dem": None}
            a["stopped"] = {"reason": "MEMORY_BUDGET", "kind": kind, "message": memwatch.describe(decision)}
            log.warning("auto step refused code=MEMORY_BUDGET kind=%s need_mb=%s used_mb=%s", kind,
                        decision["need_mb"], decision["used_mb"])
            return None
        try:
            self.connector = (_Offline() if kind == "crs" else self.app.connector_for(s))  # token renewed if due
        except AuthError as exc:
            s.resume = {"kind": kind, "area": None, "crs": extra.get("crs"), "dem": None}
            a["stopped"] = {"reason": exc.code, "kind": kind, "message": exc.message}
            return None
        self.kind, self.area, self.crs, self.dem = kind, None, extra.get("crs"), None
        self.from_pending, self.applied_crs, self.phase = False, None, None
        a["batches"] += kind == "continue"
        if kind == "continue":
            self.stages.next_batch()
        a["terrain_retries"] += kind == "terrain" and not extra.get("crs")
        a["crs_steps"] += bool(extra.get("crs"))
        if extra.get("crs"):
            s.pending_crs = None  # applied by this step (kept in the request when it succeeds)
        self._step_t0 = time.time()
        self.deadline = min(self._step_t0 + self.app.cfg.max_job_seconds, self.run_deadline)
        release_memory()
        log.info("auto step job=%s kind=%s step=%d batches=%d files_waiting=%s", self.id, kind,
                 len(a["steps"]) + 1, a["batches"], a["files_waiting"])
        self.progress({"continue": "read_tables", "crs": "qaqc_xyz"}.get(kind, "terrain_search"), None)
        return self._step()

    def _complete(self, code: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """The end of a coordinated run: one answer for the page (the last model, every step, why it ended)."""
        s, a = self.s, self.auto
        body = dict(body)
        body["auto"] = {k: a[k] for k in ("steps", "batches", "terrain_retries", "crs_steps", "stopped")}
        body["auto"]["files_waiting"] = files_waiting(getattr(s, "terrain_ctx", None)) if s.model else (
            files_waiting(s.pending_ctx) if s.pending_ctx else 0)
        if isinstance(body.get("memory"), dict):
            body["memory"] = {**body["memory"], "job_peak_mb": self.memory_peak}
        if body.get("ok"):
            body["model"] = Handler._model_info(s)
        self._validate(body)
        if self.current():
            s.progress = {"running": False, "stage": "done" if body.get("ok") else "failed",
                          "detail": body.get("error_code"), "stages": list(STAGES), "started": self.started,
                          "finished": time.time(), "job_id": self.id, "phase": "complete",
                          "model_version": s.model_version}
        stopped = a["stopped"] or {}
        log.info("auto run done job=%s steps=%d batches=%d terrain_retries=%d crs_steps=%d files_waiting=%s "
                 "stopped=%s seconds=%.1f memory_peak_mb=%s", self.id, len(a["steps"]), a["batches"],
                 a["terrain_retries"], a["crs_steps"], body["auto"]["files_waiting"], stopped.get("reason") or "-",
                 time.time() - self.started, self.memory_peak)
        return code, body

    def _validate(self, body: dict[str, Any]) -> None:
        """v5.2 stage 8: the run's final check - only now, after every scheduled step has ended. A stage still
        waiting (e.g. the DEM for a collar CRS that was not confirmed) ends BLOCKED with what it waited for."""
        st = self.stages
        try:
            snap = st.snapshot()
            for x in snap["stages"]:
                if x["key"] != "validation" and x["state"] in ("PENDING", "RUNNING"):
                    st.release(x["key"])
                    st.done(x["key"], "BLOCKED", x["reason"] or ("not reached: the run ended at "
                                                                 f"{(self.auto.get('stopped') or {}).get('reason') or body.get('error_code') or 'its last step'}"))
            summary = ((body.get("model") or {}).get("summary") or {}) if body.get("ok") else {}
            run_status = summary.get("run_status") if body.get("ok") else "FAILED"
            label = summary.get("run_label") or run_status
            stopped = (self.auto.get("stopped") or {}).get("reason")
            why = "" if run_status == "COMPLETE_SUCCESS" else (label if body.get("ok") else
                                                              f"{body.get('error_code')}: {body.get('message') or ''}")
            if stopped and stopped not in ("NO_PROGRESS",) and run_status != "COMPLETE_SUCCESS":
                why += f" (follow-up steps stopped: {stopped})"
            st.info("validation", run_status=run_status, run_label=label, steps=len(self.auto.get("steps") or []))
            st.done("validation", outcome_state(run_status), why)
            body["run_stages"] = st.snapshot()
        except Exception as exc:  # noqa: BLE001 - the stage view never changes the result
            log.warning("run stages final check failed exception=%s", type(exc).__name__)

    def run_detached(self) -> None:
        s = self.s
        try:
            code, body = self.run()
        except Exception as exc:  # never lose a job silently: report it with a diagnostic ID
            diag = secrets.token_hex(4)
            log.error("job failed diag=%s job=%s exception=%s location=%s", diag, self.id, type(exc).__name__,
                      " <- ".join(reversed(code_location(exc))) or "-")
            code, body = 500, {"ok": False, "error_code": "INTERNAL_ERROR", "diagnostic": {
                "id": diag, "category": "internal", "stage": (s.progress or {}).get("stage"),
                "exception_type": type(exc).__name__, "resolution": RESOLUTIONS["internal"]},
                "message": f"Internal server error ({type(exc).__name__}, diagnostic ID {diag}). Nothing was "
                           "stored; the previous model (if any) is unchanged.", "model": Handler._model_info(s)}
            if s.generation == self.gen:
                s.progress = {"running": False, "stage": "failed", "detail": "INTERNAL_ERROR",
                              "stages": list(STAGES), "started": self.started, "finished": time.time(),
                              "job_id": self.id, "model_version": s.model_version}
        try:
            if s.job and s.job.get("id") == self.id:
                s.job.update(state="done", http_status=code, result=body, finished=time.time())
        finally:
            s.busy.release()  # only after the result is readable: a poll never sees "idle, no result"

    def finish(self, result: ModelResult, final: bool = True) -> tuple[int, dict[str, Any]]:
        """Publish one step's outcome to the session; `final=False` (v5.0 coordinated run): the job goes on."""
        s, req = self.s, self.req
        diag = result.diagnostic or {}
        if self.timed_out:
            minutes = round(self.app.cfg.max_job_seconds / 60)
            if result.ok:
                result.message += f" (stopped at the {minutes}-minute processing limit)"
            elif result.error_code == "CANCELLED":
                result.error_code = "TIME_LIMIT"
                result.message = (f"Processing exceeded the {minutes}-minute limit of this server and was stopped "
                                  f"(diagnostic ID {diag.get('id')}). Nothing was stored; the previous model (if "
                                  "any) is unchanged. Use the hole filter or a narrower folder link.")
                diag.update(category="timeout", resolution=RESOLUTIONS["timeout"])
        if self.memory_stopped:
            snap = self.app.memory.snapshot()
            why = (f"the server's memory reached its limit ({snap.get('used_mb')} MB, hard limit "
                   f"{snap.get('hard_mb')} MB of a {snap.get('container_limit_mb') or 'unknown'} MB instance) and "
                   "this step was stopped to keep the server running")
            if result.ok:
                result.message += f" Note: {why}; retry the incomplete part later."
            elif result.error_code in ("CANCELLED", None):
                result.error_code = "MEMORY_BUDGET"
                result.message = (f"Stopped: {why}. Nothing was stored; the loaded model (if any) is unchanged. "
                                  "Retry in a minute, or process fewer holes at a time.")
                diag.update(category="memory", resolution=RESOLUTIONS["memory"])
            log.warning("job stopped code=MEMORY_BUDGET job=%s kind=%s used_mb=%s hard_mb=%s", self.id, self.kind,
                        snap.get("used_mb"), snap.get("hard_mb"))
        if result.error_code == "AUTH_EXPIRED":
            s.auth = None
            if self.kind in ("terrain", "continue", "crs"):
                s.resume = {"kind": self.kind, "area": self.area, "crs": self.crs, "dem": self.dem}
        self.app.store.touch(s)  # the end of a job counts as activity (a long run never ends the session)
        seconds = time.time() - self.started
        if not self.current():
            log.info("process status=%s code=SESSION_CLEARED http=409 diag=%s job=%s seconds=%.1f", result.status,
                     diag.get("id"), self.id, seconds)
            return 409, {"ok": False, "error_code": "SESSION_CLEARED",
                         "message": "The session was cleared while processing; the result was discarded."}
        replaced = self.phase == "drillholes"
        failure_extra: dict[str, Any] = {}
        if result.ok:
            result.release_tables()
            ctx, result.retained = result.retained, None
            if self.kind in ("terrain", "crs") and self.crs:  # a later Refresh keeps the confirmed collar CRS
                req = {**req, "mapping": {**(req.get("mapping") or {}), "crs": self.crs}}
                if s.pending_crs and s.pending_crs.get("epsg") == self.crs.get("epsg"):
                    s.pending_crs = None
            gc_crs = result.geo_context.get("crs") or {}
            applied = self.applied_crs if (self.applied_crs and gc_crs.get("status") == "CONFIRMED_BY_USER"
                                           and gc_crs.get("epsg") == self.applied_crs.get("epsg")) else None
            if applied:  # confirmed while this import ran and applied to it
                req = {**req, "mapping": {**(req.get("mapping") or {}), "crs": applied}}
                if s.pending_crs is applied:
                    s.pending_crs = None
            s.model, s.request, replaced = result, req, True  # previous model dropped only now
            self.req = req  # v5.0: a later step of the same run keeps the confirmed CRS of this one
            s.model_version += 1
            if ctx is not None or self.kind == "import":
                self.app.keep_context(s, ctx)  # a new import replaces (or drops) the terrain context
            if self.kind == "import" or self.from_pending:
                s.pending_ctx = s.pending_request = None
            if s.pending_crs and s.pending_crs.get("epsg") != (result.geo_context.get("crs") or {}).get("epsg"):
                # v4.9: confirmed too late for this run (while the model was being built): the page applies it now
                # by a rebuild from session memory - never left as "accepted" while the model shows CRS UNKNOWN
                failure_extra["crs_pending"] = {"epsg": s.pending_crs.get("epsg"),
                                                "rebuild": bool(getattr(s, "terrain_ctx", None))}
                log.info("crs pending after run kind=%s rebuild=%s", self.kind, bool(getattr(s, "terrain_ctx", None)))
        else:
            pending = result.retained if result.error_code == "READ_INCOMPLETE" else None
            result.retained = None
            if self.kind == "import" or self.from_pending:
                # a new import replaces an earlier pending one; the loaded model (if any) is unchanged
                keep = pending is not None and self.app.cfg.max_terrain_contexts > 0
                s.pending_ctx, s.pending_request = (pending, req) if keep else (None, None)
            if result.status in ("NEEDS_MAPPING", "NO_MODEL"):
                failure_extra = {"schema": result.schema, "report": result.report_md,
                                 "discovery": result.manifest.get("discovery", []),
                                 "discovery_steps": result.discovery, "audit": result.audit,
                                 "terrain_report": result.terrain_report,
                                 "candidate": {"source": {k: result.source.get(k) for k in ("name", "url", "id")},
                                               "summary": result.summary, "request": {k: req.get(k) for k in (
                                                   "source_url", "holes", "project_name", "mapping")}}}
            elif result.discovery:  # FAILED: what the run reached, read and refused, and where it stopped
                failure_extra = {"discovery_steps": result.discovery}
            # v4.5: files Continue processing can still read for a run that has no model yet
            failure_extra["files_waiting"] = files_waiting(s.pending_ctx) if s.pending_ctx else 0
        if final:
            s.progress = {"running": False, "stage": "done" if result.ok else "failed", "detail": result.error_code,
                          "stages": list(STAGES), "started": self.started, "finished": time.time(), "job_id": self.id,
                          "phase": "complete", "model_version": s.model_version}
        else:  # the page redraws the published model while the run continues
            s.progress = {**(s.progress or {}), "phase": "partial", "model_version": s.model_version}
        body = {"ok": result.ok, "status": result.status, "error_code": result.error_code,
                "message": scrub_secrets(result.message), "replaced": replaced,
                "source_unchanged": (self.previous_fp == result.manifest.get("fingerprint"))
                if self.refresh and replaced else None, "model": Handler._model_info(s),
                "diagnostic": public_diagnostic(diag), **failure_extra,
                "memory": {"job_peak_mb": getattr(self, "memory_peak", None),
                           **{k: v for k, v in self.app.memory.snapshot().items()
                              if k in ("state", "used_mb", "soft_mb", "hard_mb", "container_limit_mb")}}}
        code = 200 if result.ok else ERROR_HTTP.get(result.error_code or "", 422)
        log.info("process status=%s code=%s http=%s diag=%s job=%s kind=%s phase=%s seconds=%.1f background=%s "
                 "incomplete=%s memory_peak_mb=%s", result.status, result.error_code, code, diag.get("id"), self.id,
                 self.kind, self.phase or "-", seconds, self.background,
                 ",".join((result.summary or {}).get("incomplete_stages") or []) or "-", getattr(self, "memory_peak", None))
        return code, body


# ----------------------------------------------------------------------------- factory
def make_server(host: str = "127.0.0.1", port: int = 8050, env: Mapping[str, str] | None = None, *,
                connector_factory: ConnectorFactory | None = None, oauth_http=None, iap_verifier=None,
                store: SessionStore | None = None) -> DashboardServer:
    """Build the server after checking that the configuration is safe.

    Real-data modes (oauth, service_account) start only in an approved cloud environment;
    demo mode serves synthetic fixtures only and may run anywhere."""
    env = dict(os.environ) if env is None else dict(env)
    cfg = ServerConfig.from_env(env)
    cfg.auth.validate(env)
    mode = cfg.auth.mode
    cloud = None
    sources: list[dict] = []
    probe_factory = None
    if mode in ("oauth", "service_account"):
        cloud = require_cloud("serve real Google Drive project data", env)
    if connector_factory is None:
        if mode == "demo":
            from .demo import demo_connector, demo_sources

            shared = demo_connector()
            sources = demo_sources()
            connector_factory = lambda s: shared  # noqa: E731
        elif mode == "service_account":
            from ..connectors.gdrive import GoogleDriveConnector

            shared_sa = GoogleDriveConnector.from_env(env=env)
            connector_factory = lambda s: shared_sa  # noqa: E731
            probe_factory = lambda s: GoogleDriveConnector.from_env(env=env)  # noqa: E731
        elif cfg.auth.shared_reader:  # v5.4: one read-only service account for every signed-in (allowlisted) user
            from ..connectors.gdrive import GoogleDriveConnector

            GoogleDriveConnector.from_env(env=env)  # a bad or missing key stops the start, never a user's run
            connector_factory = lambda s: GoogleDriveConnector.from_env(env=env)  # noqa: E731 - per-run counters
            probe_factory = connector_factory
        else:
            from ..connectors.gdrive import GoogleDriveConnector

            holder: list[App] = []

            def connector_factory(s: Session) -> SourceConnector:
                # the token is renewed (refresh token, session memory) before it expires - also in the
                # middle of a long import - so the run does not stop after the 1-hour token lifetime
                renew = (lambda: holder[0].renew_token(s, force=True)) if (s.auth or {}).get("refresh_token") else None
                return GoogleDriveConnector.from_access_token(s.auth["access_token"], s.user,
                                                              expires_at=s.auth.get("expires_at"), renew=renew)
    elif mode == "demo":
        try:
            from .demo import demo_sources

            sources = demo_sources()
        except RuntimeError:
            sources = []
    oauth = GoogleOAuth(cfg.auth, http=oauth_http) if mode == "oauth" else None
    app = App(cfg, connector_factory, cloud_env=cloud, oauth=oauth, iap_verifier=iap_verifier,
              demo_sources=sources, store=store, probe_factory=probe_factory)
    if mode == "oauth" and "holder" in locals():
        holder.append(app)
    srv = DashboardServer((host, port), app)
    app.store.start_sweeper()
    app.memory.start()
    return srv


def serve(host: str = "127.0.0.1", port: int = 8050, env: Mapping[str, str] | None = None) -> None:
    srv = make_server(host, port, env)
    from ..terrain import capability

    if config.raster_terrain():  # v4.9: project rasters are not read by default - no GDAL probe
        capability.check_at_startup_async()  # child process: raster support known before the first job
    mode = srv.app.mode
    note = "SYNTHETIC DEMO DATA ONLY" if mode == "demo" else f"auth={mode}, cloud={srv.app.cloud_env}"
    print(f"NGM | Geological 3D Dashboard on http://{host}:{srv.server_address[1]}  ({note})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
