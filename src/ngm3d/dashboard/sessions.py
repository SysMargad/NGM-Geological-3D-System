"""Server-side user sessions, held in process memory only.

Each browser gets a random, HttpOnly session cookie. Everything a user loads - the
processed model, QA/QC report, source summary, schema confirmations and their Google
access token - is kept in that user's Session object and nowhere else: no disk, no
database, no cache. A session's data is dropped when the user clears it, signs out, loads
a replacement dataset, after the idle/absolute timeout, or when the server restarts.

Python cannot guarantee that freed memory is overwritten immediately; dropping every
reference makes it unreachable and eligible for garbage collection.
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable


class SessionLimitError(RuntimeError):
    """All session slots are in use by running jobs."""


@dataclass(eq=False)
class Session:
    sid: str
    created: float
    last_seen: float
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
    busy: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def authenticated(self) -> bool:
        return self.user is not None

    def clear_data(self) -> None:
        self.model = None
        self.terrain_ctx = None
        self.pending_ctx = None
        self.pending_request = None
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


class SessionStore:
    def __init__(self, idle_seconds: float = 1800, max_age_seconds: float = 8 * 3600, max_sessions: int = 20,
                 clock: Callable[[], float] = time.monotonic):
        self.idle_seconds = idle_seconds
        self.max_age_seconds = max_age_seconds
        self.max_sessions = max_sessions
        self.clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ basics
    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)

    def _expired(self, s: Session, now: float) -> bool:
        return now - s.last_seen > self.idle_seconds or now - s.created > self.max_age_seconds

    def create(self) -> Session:
        now = self.clock()
        with self._lock:
            self._sweep_locked(now)
            if len(self._sessions) >= self.max_sessions:
                self._evict_locked()
            s = Session(sid=secrets.token_urlsafe(32), created=now, last_seen=now)
            self._sessions[s.sid] = s
            return s

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        now = self.clock()
        with self._lock:
            s = self._sessions.get(sid)
            if s is None:
                return None
            if self._expired(s, now) and not s.busy.locked():
                self._sessions.pop(sid, None)
                s.wipe()
                return None
            s.last_seen = now
            return s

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

    def destroy(self, s: Session | None) -> None:
        if s is None:
            return
        with self._lock:
            if self._sessions.get(s.sid) is s:
                self._sessions.pop(s.sid, None)
        s.wipe()

    # ------------------------------------------------------------------ expiry
    def _evict_locked(self) -> None:
        idle = [s for s in self._sessions.values() if not s.busy.locked()]
        if not idle:
            raise SessionLimitError("Too many active sessions; try again in a few minutes.")
        # unauthenticated sessions first, then the least recently used one
        victim = min(idle, key=lambda s: (s.authenticated, s.last_seen))
        self._sessions.pop(victim.sid, None)
        victim.wipe()

    def _sweep_locked(self, now: float) -> int:
        dead = [s for s in self._sessions.values() if self._expired(s, now) and not s.busy.locked()]
        for s in dead:
            self._sessions.pop(s.sid, None)
            s.wipe()
        return len(dead)

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked(self.clock())

    def clear_all(self) -> None:
        with self._lock:
            for s in self._sessions.values():
                s.wipe()
            self._sessions.clear()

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
