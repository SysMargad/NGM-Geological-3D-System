"""Server-side user sessions, held in process memory only.

Each browser gets a random, HttpOnly session cookie. Everything a user loads - the
processed model, QA/QC report, source summary, schema confirmations and their Google
access token - is kept in that user's Session object and nowhere else: no disk, no
database, no cache. A session's data is dropped when the user clears it, signs out, loads
a replacement dataset, after the idle/absolute timeout, or when the server restarts.

v4.7 session policy (configurable, server.session_idle_minutes / session_max_hours, env
NGM_SESSION_IDLE_MINUTES / NGM_SESSION_MAX_HOURS):
* idle timeout (default 120 min) - renewed only by the user's own requests and interactions
  (`get(..., touch=True)`); the page's keep-alive heartbeat reads the session without renewing it;
* a running job keeps its session (never expired while busy) and its end counts as activity;
* maximum lifetime of a sign-in (default 8 h) counted from the last Google sign-in - the same
  account signing in again renews it; inactive sessions are never kept alive indefinitely;
* why a session ended is remembered for a day as (hash of the ID -> reason, time) only - no user,
  no data - so the dashboard can say "expired after inactivity" instead of guessing. A session ID
  this process never saw means the server restarted (memory is not persistent) or it ended earlier.

Python cannot guarantee that freed memory is overwritten immediately; dropping every
reference makes it unreachable and eligible for garbage collection.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable


class SessionLimitError(RuntimeError):
    """All session slots are in use by running jobs."""


@dataclass(eq=False)
class Session:
    sid: str
    created: float
    last_seen: float  # last user activity (idle timeout)
    auth_at: float | None = None  # last successful sign-in (maximum lifetime of an authenticated session)
    user: str | None = None  # signed-in identity (e-mail), None until authenticated
    auth: dict[str, Any] | None = field(default=None, repr=False)  # OAuth token data (server memory only)
    oauth_pending: dict[str, Any] | None = field(default=None, repr=False)  # state / PKCE verifier / nonce
    model: Any = field(default=None, repr=False)  # engine.ModelResult (tables released)
    request: dict[str, Any] | None = field(default=None, repr=False)  # request that produced `model`
    progress: dict[str, Any] = field(default_factory=dict)
    generation: int = 0  # bumped by clear/sign-out: a job that started earlier must not store its result
    cancel_requested: bool = False  # set by POST /api/cancel; the running job stops at its next step
    job: dict[str, Any] | None = field(default=None, repr=False)  # current / last job: state and result
    model_version: int = 0  # bumped whenever `model` changes (drillholes first, then with terrain)
    # packed normalised drillhole tables of the loaded model, for terrain retry / another area
    # (engine.terrain_update) - memory only, dropped with the model; at most a few sessions keep one
    terrain_ctx: Any = field(default=None, repr=False)
    # v4.5: context of an import whose read stage stopped before any model existed (READ_INCOMPLETE)
    # - Continue processing resumes it; memory only, replaced by the next import, dropped with the data
    pending_ctx: Any = field(default=None, repr=False)
    pending_request: dict[str, Any] | None = field(default=None, repr=False)
    # v4.7: collar CRS the user confirmed while an import was still running (applied before terrain)
    pending_crs: dict[str, Any] | None = field(default=None, repr=False)
    # v4.7: an action refused because Google sign-in had expired, resumed after the same account
    # signs in again ({"kind": "terrain" | "continue", ...validated parameters}) - memory only
    resume: dict[str, Any] | None = field(default=None, repr=False)
    # v4.7: what the DEM-first precheck of the last import found (collar CRS evidence, repository DEMs)
    early: dict[str, Any] | None = field(default=None, repr=False)
    # v5.2: the eight stages of the current / last Generate (coordinator.RunStages; counts and codes only)
    run_stages: Any = field(default=None, repr=False)
    # v4.9: the signed-in user confirmed that this project's location may be shown on Google Maps (a hash of
    # the model's source; a new project asks again) - memory only
    map_consent: str | None = field(default=None, repr=False)
    # v5.4: IP 3D inversion grids of the loaded model (dashboard.ip_service.IpState; memory only)
    ip: Any = field(default=None, repr=False)
    client_errors: int = 0  # v4.9: page error reports logged for this session (bounded)
    refresh_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    busy: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def authenticated(self) -> bool:
        return self.user is not None

    def clear_data(self) -> None:
        self.model = None
        self.terrain_ctx = None
        self.pending_ctx = None
        self.pending_request = None
        self.pending_crs = None
        self.resume = None
        self.early = None
        self.run_stages = None
        self.ip = None
        self.map_consent = None
        self.request = None
        self.progress = {}
        self.job = None
        self.generation += 1
        self.cancel_requested = True  # a running job stops instead of finishing for nothing

    def wipe(self) -> None:
        self.clear_data()
        self.auth = None
        self.oauth_pending = None
        self.user = None


END_REASONS = ("IDLE_TIMEOUT", "MAX_LIFETIME", "SIGNED_OUT", "EVICTED_SESSION_LIMIT", "SERVER_STOPPED")
_GONE_KEEP_S = 24 * 3600
_GONE_MAX = 2000


def sid_key(sid: str) -> str:
    """A one-way key of a session ID (what is remembered after the session ended)."""
    return hashlib.sha256(sid.encode()).hexdigest()[:24]


class SessionStore:
    def __init__(self, idle_seconds: float = 7200, max_age_seconds: float = 8 * 3600, max_sessions: int = 20,
                 clock: Callable[[], float] = time.monotonic):
        self.idle_seconds = idle_seconds
        self.max_age_seconds = max_age_seconds
        self.max_sessions = max_sessions
        self.clock = clock
        self._sessions: dict[str, Session] = {}
        self._gone: OrderedDict[str, tuple[str, float]] = OrderedDict()  # sid key -> (reason, when)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # called (outside the lock) with every session that ends, before its data is dropped:
        # the server revokes its Google tokens and releases its terrain context
        self.on_end: Callable[[Session, str], None] | None = None

    # ------------------------------------------------------------------ basics
    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)

    def _end_reason(self, s: Session, now: float) -> str | None:
        if s.busy.locked():
            return None  # a running job keeps its session
        if now - (s.auth_at if s.auth_at is not None else s.created) > self.max_age_seconds:
            return "MAX_LIFETIME"
        if now - s.last_seen > self.idle_seconds:
            return "IDLE_TIMEOUT"
        return None

    def _expired(self, s: Session, now: float) -> bool:
        return self._end_reason(s, now) is not None

    def remaining(self, s: Session) -> dict[str, int]:
        """Seconds until the idle timeout and the maximum lifetime end this session."""
        now = self.clock()
        idle = self.idle_seconds - (now - s.last_seen)
        life = self.max_age_seconds - (now - (s.auth_at if s.auth_at is not None else s.created))
        return {"idle_s": max(0, int(idle)), "lifetime_s": max(0, int(life)),
                "expires_in_s": max(0, int(min(idle, life))),
                "ends_by": "MAX_LIFETIME" if life <= idle else "IDLE_TIMEOUT"}

    def touch(self, s: Session) -> None:
        with self._lock:
            s.last_seen = self.clock()

    def signed_in(self, s: Session) -> None:
        with self._lock:
            s.auth_at = s.last_seen = self.clock()

    def _bury_locked(self, s: Session, reason: str, now: float) -> None:
        self._gone[sid_key(s.sid)] = (reason, now)
        while len(self._gone) > _GONE_MAX:
            self._gone.popitem(last=False)
        for k in [k for k, (_, t) in self._gone.items() if now - t > _GONE_KEEP_S]:
            self._gone.pop(k, None)

    def end_reason(self, sid: str | None) -> dict[str, Any] | None:
        """Why the session behind a cookie no longer exists (None = it does / no cookie)."""
        if not sid:
            return None
        with self._lock:
            if sid in self._sessions:
                return None
            gone = self._gone.get(sid_key(sid))
        if gone:
            return {"reason": gone[0], "ended_s_ago": int(self.clock() - gone[1])}
        return {"reason": "UNKNOWN_TO_THIS_SERVER"}

    def _end(self, ended: list[tuple[Session, str]]) -> None:
        for s, reason in ended:
            if self.on_end is not None:
                try:
                    self.on_end(s, reason)
                except Exception:  # noqa: BLE001 - cleanup hooks never keep data alive
                    pass
            s.wipe()

    def create(self) -> Session:
        now = self.clock()
        ended: list[tuple[Session, str]] = []
        try:
            with self._lock:
                ended = self._sweep_locked(now)
                if len(self._sessions) >= self.max_sessions:
                    ended.append(self._evict_locked(now))
                s = Session(sid=secrets.token_urlsafe(32), created=now, last_seen=now)
                self._sessions[s.sid] = s
                return s
        finally:
            self._end(ended)

    def get(self, sid: str | None, touch: bool = True) -> Session | None:
        """The session behind a cookie. `touch` = a user request (renews the idle timeout); the
        page's keep-alive heartbeat passes touch=False."""
        if not sid:
            return None
        now = self.clock()
        ended: list[tuple[Session, str]] = []
        with self._lock:
            s = self._sessions.get(sid)
            if s is None:
                return None
            reason = self._end_reason(s, now)
            if reason:
                self._sessions.pop(sid, None)
                self._bury_locked(s, reason, now)
                ended.append((s, reason))
                s = None
            elif touch:
                s.last_seen = now
        self._end(ended)
        return s

    def sessions_of(self, user: str) -> list[Session]:
        """Live sessions of one signed-in account (most recent first) - for recovery after the same
        account signs in again."""
        now = self.clock()
        with self._lock:
            out = [s for s in self._sessions.values() if s.user == user and not self._expired(s, now)]
        return sorted(out, key=lambda s: -s.last_seen)

    def alive(self, s: Session) -> bool:
        with self._lock:
            return self._sessions.get(s.sid) is s

    def rotate(self, s: Session) -> Session:
        """New session ID for the same session (after sign-in: prevents session fixation)."""
        with self._lock:
            self._sessions.pop(s.sid, None)
            s.sid = secrets.token_urlsafe(32)
            self._sessions[s.sid] = s
            return s

    def destroy(self, s: Session | None, reason: str = "SIGNED_OUT") -> None:
        if s is None:
            return
        with self._lock:
            if self._sessions.get(s.sid) is s:
                self._sessions.pop(s.sid, None)
                self._bury_locked(s, reason, self.clock())
        self._end([(s, reason)])

    def discard(self, s: Session) -> None:
        """Remove a session object whose data moved to another session (recovery): nothing is wiped."""
        with self._lock:
            if self._sessions.get(s.sid) is s:
                self._sessions.pop(s.sid, None)

    # ------------------------------------------------------------------ expiry
    def _evict_locked(self, now: float) -> tuple[Session, str]:
        idle = [s for s in self._sessions.values() if not s.busy.locked()]
        if not idle:
            raise SessionLimitError("Too many active sessions; try again in a few minutes.")
        # unauthenticated sessions first, then the least recently used one
        victim = min(idle, key=lambda s: (s.authenticated, s.last_seen))
        self._sessions.pop(victim.sid, None)
        self._bury_locked(victim, "EVICTED_SESSION_LIMIT", now)
        return victim, "EVICTED_SESSION_LIMIT"

    def _sweep_locked(self, now: float) -> list[tuple[Session, str]]:
        dead = [(s, r) for s in list(self._sessions.values()) if (r := self._end_reason(s, now))]
        for s, r in dead:
            self._sessions.pop(s.sid, None)
            self._bury_locked(s, r, now)
        return dead

    def sweep(self) -> int:
        with self._lock:
            dead = self._sweep_locked(self.clock())
        self._end(dead)
        return len(dead)

    def clear_all(self) -> None:
        with self._lock:
            dead = [(s, "SERVER_STOPPED") for s in self._sessions.values()]
            self._sessions.clear()
        self._end(dead)

    def start_sweeper(self, interval: float = 60.0) -> None:
        if self._thread:
            return

        def loop() -> None:
            while not self._stop.wait(interval):
                self.sweep()

        self._thread = threading.Thread(target=loop, name="ngm3d-session-sweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.clear_all()
