"""Google Drive connector (read-only).

Authentication, either:
  * the signed-in user's own Google OAuth access token (drive.readonly) - the user sees
    exactly the folders their Google account can open; or
  * an approved read-only service account (GOOGLE_SERVICE_ACCOUNT_JSON secret) - folders must
    be shared with the service account's e-mail.
A Drive link by itself grants nothing: access is always checked by Google. The connector has
no code path that writes to Drive. File content is downloaded into memory only.

Listing (v4.3): one folder per files.list request, read sequentially, with the simplest request
that works - `'<folder>' in parents and trashed = false`, corpora=user, spaces=drive, a small
page and a small field mask; photos/video/audio are filtered here, not in the query. When a
strategy fails (Google server error after bounded retries, or a permission-type refusal) the
next one is tried explicitly: user -> drive (verified driveId, shared drives only) ->
user_minimal (id,name,mimeType; metadata per data file afterwards) -> allDrives (last). A
strategy that keeps failing with server errors is switched off for the rest of the run (circuit
breaker), so an identical failing request is not repeated folder after folder. A folder that
cannot be listed is reported - never treated as empty.

Errors are classified by HTTP status AND Google reason (connectors/drive_errors.py): a rate
limit is retried with backoff and never reported as a permission problem. Every failed request
is recorded (method, parameter names, corpus, page size, query shape, attempt, duration, Google
request ID, fallback) under the run's diagnostic ID; logs never contain IDs, names or tokens.
"""

from __future__ import annotations

import io
import json
import logging
import os
import random
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .. import config
from ..models import (GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, GOOGLE_SHORTCUT_MIME, SourceFile,
                      SourceRoot)
from .base import SourceAccessError, SourceConnector
from .drive_errors import (FATAL_CODES, RESOLUTION, DriveError, classify, describe_request, drive_link,
                           request_id, sanitize_message)
from .drive_errors import http_status as _http_status  # noqa: F401  (kept for callers)
from .urls import InvalidSourceURL, parse_drive_url

log = logging.getLogger(__name__)

READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
RESOURCE_KEY_HEADER = "X-Goog-Drive-Resource-Keys"
# files.get - one item (the root's driveId tells whether it lives in a shared drive)
_FILE_FIELDS = ("id,name,mimeType,size,md5Checksum,modifiedTime,version,driveId,resourceKey,"
                "shortcutDetails(targetId,targetMimeType,targetResourceKey)")
# files.list - what the pipeline needs per child: no parents (one folder per request), no capabilities
_LIST_FIELDS = ("id,name,mimeType,size,md5Checksum,modifiedTime,version,resourceKey,"
                "shortcutDetails(targetId,targetMimeType,targetResourceKey)")
_MINIMAL_FIELDS = "id,name,mimeType"

# Photos, scans and media are never data for the model: dropped after listing (metadata only).
_MEDIA_MIMES = frozenset({"image/jpeg", "image/png", "image/heic", "image/heif", "image/gif", "image/bmp",
                          "image/webp", "image/x-adobe-dng", "image/x-canon-cr2", "image/x-nikon-nef",
                          "image/x-sony-arw"})


def is_media(mime: str | None) -> bool:
    m = mime or ""
    return m.startswith(("video/", "audio/")) or m in _MEDIA_MIMES


@dataclass(frozen=True)
class Strategy:
    """One way of listing a folder's children."""
    name: str
    corpus: str  # files.list corpora
    fields: str  # per-item field mask
    enrich: bool = False  # minimal listing: each data file's metadata is read afterwards (files.get)


STRATEGIES = {s.name: s for s in (
    Strategy("user", "user", _LIST_FIELDS),
    Strategy("drive", "drive", _LIST_FIELDS),
    Strategy("user_minimal", "user", _MINIMAL_FIELDS, enrich=True),
    Strategy("allDrives", "allDrives", _LIST_FIELDS),
)}
# corpora=drive needs the shared drive's ID, verified from the root's own metadata (files.get)
ORDER_SHARED = ("user", "drive", "user_minimal", "allDrives")
ORDER_MY_DRIVE = ("user", "user_minimal", "allDrives")
# error categories after which the next strategy is tried (a rate limit is not one: same quota)
_FALLBACK_CATEGORIES = {"permission", "shared_drive", "not_found", "backend", "other"}


class GoogleDriveConnector(SourceConnector):
    source_type = "google_drive"

    def __init__(self, service: Any, service_account_email: str | None = None,
                 retries: int | None = None, sleep: Callable[[float], None] = time.sleep,
                 user_email: str | None = None, rng: random.Random | None = None):
        cfg = config.system().get("google_drive", {})
        self.service = service
        if user_email:
            self.identity = f"your Google account ({user_email})"
            self.share_hint = ("Ask the folder owner to share it with your Google account (Viewer is enough). "
                               "Do not make confidential folders public.")
        else:
            self.identity = service_account_email or "the configured service account"
            self.share_hint = (f"Share the folder with {self.identity} as Viewer (read-only is enough). "
                               "Do not make confidential folders public.")
        # rate limits are retried longer than server errors: a 5xx that repeats is not waited out
        self.retries = int(retries if retries is not None else cfg.get("retries", 6))
        self.backend_retries = int(cfg.get("backend_retries", 2))
        self.page_size = int(cfg.get("page_size", 100))
        self.max_files = int(cfg.get("max_files", 20000))
        self.max_bytes = int(float(cfg.get("max_file_mb", 250)) * 1024 * 1024)
        self.export_mime = cfg.get("google_sheet_export_mime")
        self.max_tree_items = int(cfg.get("max_tree_items", 100000))
        self.backoff_base = float(cfg.get("backoff_base_s", 1.0))
        self.backoff_max = float(cfg.get("backoff_max_s", 32))
        self.retry_budget = float(cfg.get("retry_budget_s", 120))
        self.run_retry_budget = float(cfg.get("run_retry_budget_s", 300))
        self.base_interval = float(cfg.get("min_request_interval_ms", 100)) / 1000.0
        self.backend_interval = float(cfg.get("backend_slowdown_ms", 250)) / 1000.0
        self.breaker_threshold = max(1, int(cfg.get("circuit_breaker_failures", 2)))
        self.diag_id = ""  # the run's diagnostic ID (set by the engine), written in every request log line
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._last_request = 0.0
        self._reset_run()

    def _reset_run(self) -> None:
        """Per-run state (a run starts with resolve): caches, counters, strategy health."""
        self._meta: dict[str, dict] = {}  # metadata of items already fetched (memory only)
        self._rkeys: dict[str, str] = {}  # resource keys seen
        self._mode: str | None = None  # the strategy that worked for the root
        self._fails: dict[str, int] = {}  # consecutive server-error failures per strategy
        self._tripped: set[str] = set()  # strategies switched off for this run (circuit breaker)
        self.counters = {"requests": 0, "retries": 0, "rate_limited": 0, "backend_errors": 0, "fallbacks": 0,
                         "downloads": 0, "bytes": 0}
        self.timers = {"request_s": 0.0, "retry_wait_s": 0.0, "throttle_wait_s": 0.0}  # where the time went
        self.failed_requests: list[dict] = []
        self.mode_fallbacks: list[dict] = []
        self.incomplete_search = False
        self.photo_cutoff: float | None = None  # set during a terrain search (list_tree media_cutoff)
        self.last_truncated = False  # the last folder listing stopped early (photo folder)
        self.min_interval = self.base_interval
        self._waited_total = 0.0  # all backoff waits of this run (bounded)

    # ------------------------------------------------------------------ factory
    @classmethod
    def from_env(cls, env_var: str | None = None, env: dict[str, str] | None = None) -> "GoogleDriveConnector":
        """Build from the service-account secret. The secret is never logged or written."""
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        env_var = env_var or config.system()["google_drive"]["credentials_env"]
        raw = (os.environ if env is None else env).get(env_var)
        if not raw:
            raise SourceAccessError(
                "NO_CREDENTIALS",
                f"Google Drive credentials are not configured (secret {env_var} is empty). "
                "Provide a read-only service account key through the platform's secret manager.")
        try:
            info = json.loads(raw)
        except json.JSONDecodeError:
            raise SourceAccessError("BAD_CREDENTIALS",
                                    f"Secret {env_var} is not valid JSON (content not shown).") from None
        scopes = config.system()["google_drive"]["scopes"]
        if any(s != READONLY_SCOPE for s in scopes):
            raise SourceAccessError("SCOPE_NOT_READONLY", "Only the drive.readonly scope is allowed")
        try:
            creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
        except (ValueError, KeyError):
            raise SourceAccessError("BAD_CREDENTIALS",
                                    f"Secret {env_var} is not a valid service account key (content not shown).") from None
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return cls(service, service_account_email=info.get("client_email"))

    @classmethod
    def from_access_token(cls, access_token: str, user_email: str, expires_at: float | None = None,
                          renew: "Callable[[], tuple[str, float]] | None" = None) -> "GoogleDriveConnector":
        """Connector acting as the signed-in user (OAuth access token with drive.readonly).
        The token stays in server memory; it is never logged, stored or sent to the browser.
        v4.7: `renew()` -> (access token, expiry epoch seconds) is called by google-auth before a request
        once the token is about to expire, so a long run keeps working after the 1-hour token lifetime
        (the refresh token itself stays in the session, not in the connector)."""
        import datetime as _dt

        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        if not access_token:
            raise SourceAccessError("NOT_SIGNED_IN", "Sign in with Google to read Drive folders.")
        kw: dict[str, Any] = {}
        if renew is not None and expires_at:
            def handler(request, scopes):  # noqa: ARG001 - google-auth refresh_handler signature
                from google.auth.exceptions import RefreshError

                try:
                    token, exp = renew()
                except Exception as exc:  # noqa: BLE001 - reported as AUTH_EXPIRED (drive_errors.classify)
                    raise RefreshError("the Google sign-in could not be renewed") from exc
                return token, _dt.datetime.fromtimestamp(exp, _dt.timezone.utc).replace(tzinfo=None)

            kw = {"expiry": _dt.datetime.fromtimestamp(expires_at, _dt.timezone.utc).replace(tzinfo=None),
                  "refresh_handler": handler}
        creds = Credentials(token=access_token, scopes=config.system()["google_drive"]["scopes"], **kw)
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return cls(service, user_email=user_email)

    # ------------------------------------------------------------------ requests
    def _throttle(self) -> None:
        wait = self._last_request + self.min_interval - time.monotonic()
        if wait > 0:
            self._sleep(wait)
            self.timers["throttle_wait_s"] += wait
        self._last_request = time.monotonic()

    def metrics(self) -> dict:
        """Counters and time split of this run (per-stage performance report; counts only)."""
        return {**self.counters, **{k: round(v, 3) for k, v in self.timers.items()}}

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        """Exponential backoff with jitter (half fixed, half random), bounded; never shorter than
        the server's Retry-After."""
        ceiling = min(self.backoff_max, self.backoff_base * (2 ** attempt))
        delay = ceiling / 2 + self._rng.uniform(0, ceiling / 2)
        if retry_after is not None:
            delay = max(delay, min(retry_after, 120.0))
        return delay

    def _remember_key(self, item_id: str | None, key: str | None) -> None:
        if item_id and key:
            self._rkeys[item_id] = key

    def _remember(self, meta: dict) -> None:
        self._remember_key(meta.get("id"), meta.get("resourceKey"))
        details = meta.get("shortcutDetails") or {}
        self._remember_key(details.get("targetId"), details.get("targetResourceKey"))

    def _apply_keys(self, request: Any, ids) -> None:
        pairs = [f"{i}/{self._rkeys[i]}" for i in ids or () if i in self._rkeys]
        headers = getattr(request, "headers", None)
        if pairs and isinstance(headers, dict):
            headers[RESOURCE_KEY_HEADER] = ",".join(pairs)

    def _note_error(self, err: DriveError) -> None:
        if err.category == "rate_limit":
            self.counters["rate_limited"] += 1
            self.min_interval = min(1.0, max(self.min_interval * 2, 0.25))  # slow down for the rest
        elif err.category == "backend":
            self.counters["backend_errors"] += 1
            self.min_interval = min(1.0, max(self.min_interval, self.backend_interval))

    def _record(self, desc: dict, err: DriveError, exc: Exception, op: str, attempt: int, limit: int, ms: int,
                next_step: str) -> dict:
        """One failed request: kept for the signed-in user's report and written as one log line
        (method, parameter names, corpus, page size, query shape, status, reason, duration, Google
        request ID - no IDs, names, values or tokens)."""
        rec = {**desc, "diag": self.diag_id or None, "operation": op, "http_status": err.http_status,
               "reason": err.reason or None, "category": err.category, "message": sanitize_message(err.message),
               "attempt": attempt + 1, "max_attempts": limit + 1, "ms": ms, "request_id": request_id(exc),
               "next": next_step, "fallback": None}
        self.failed_requests.append(rec)
        del self.failed_requests[:-200]
        log.warning("drive request failed diag=%s op=%s method=%s strategy=%s corpus=%s page_size=%s params=%s "
                    "q_parents=%s q_terms=%s fields=%s attempt=%s/%s http=%s reason=%s ms=%s request_id=%s next=%s "
                    "message=%s", rec["diag"] or "-", op, rec["method"], rec["strategy"] or "-", rec["corpus"] or "-",
                    rec["page_size"] or "-", ",".join(rec["params"]) or "-", rec["q_parents"], rec["q_terms"],
                    rec["field_count"], rec["attempt"], rec["max_attempts"], err.http_status, err.reason or "-", ms,
                    rec["request_id"] or "-", next_step, rec["message"] or "-")
        return rec

    def _may_retry(self, err: DriveError, attempt: int, waited: float) -> tuple[bool, int]:
        limit = 0 if not err.retryable else self.retries if err.category == "rate_limit" else self.backend_retries
        ok = (err.retryable and attempt < limit and waited < self.retry_budget
              and self._waited_total < self.run_retry_budget)
        return ok, limit

    def _wait(self, attempt: int, err: DriveError) -> float:
        delay = self._backoff(attempt, err.retry_after)
        self._waited_total += delay
        self.timers["retry_wait_s"] += delay
        self._sleep(delay)
        self.counters["retries"] += 1
        return delay

    def _execute(self, request: Any, what: str, op: str = "request", ids=(), desc: dict | None = None) -> Any:
        """Run one Drive request with bounded retries. Raises SourceAccessError whose `detail`
        holds the actual HTTP status, Google reason and message, operation, retry count and the
        failed request's record."""
        self._apply_keys(request, ids)
        desc = desc or describe_request(op)
        attempt, waited = 0, 0.0
        while True:
            self._throttle()
            started = time.monotonic()
            try:
                self.counters["requests"] += 1
                out = request.execute(num_retries=0)
                self.timers["request_s"] += time.monotonic() - started
                return out
            except Exception as exc:  # googleapiclient.errors.HttpError and transport errors
                self.timers["request_s"] += time.monotonic() - started
                ms = int((time.monotonic() - started) * 1000)
                err = classify(exc)
                self._note_error(err)
                retry, limit = self._may_retry(err, attempt, waited)
                rec = self._record(desc, err, exc, op, attempt, limit, ms, "retry" if retry else "give_up")
                if retry:
                    waited += self._wait(attempt, err)
                    attempt += 1
                    continue
                raise self._error(err, what, op, attempt, rec) from None

    def _error(self, err: DriveError, what: str, op: str, retries: int, rec: dict | None = None) -> SourceAccessError:
        code, status, reason = err.code, err.http_status, err.reason
        why = f"HTTP {status}" if status is not None else "no response"
        why += f", {reason}" if reason else ""
        messages = {
            "NOT_FOUND": f"{what}: not found, or {self.identity} has no access to it ({why}). {self.share_hint}",
            "ACCESS_DENIED": f"{what}: Google Drive refused access for {self.identity} ({why}). {self.share_hint}",
            "SHARED_DRIVE_ACCESS": f"{what}: Google Drive requires shared-drive membership for this request ({why}).",
            "RATE_LIMITED": f"{what}: Google Drive rate limit ({why}) - still limited after {retries} retries with "
                            "backoff. This is not a permission problem; wait 1-2 minutes and press Refresh.",
            "QUOTA_EXCEEDED": f"{what}: the Google Drive API quota is exhausted ({why}). Retry later.",
            "AUTH_EXPIRED": "Google sign-in has expired. Sign in again, then retry.",
            "OAUTH_SCOPE": f"{what}: the Google sign-in did not grant read-only Drive access ({why}). Sign out, sign "
                           "in again and allow Google Drive read access.",
            "APP_NOT_AUTHORIZED": f"{what}: Google says this app is not authorised for the item ({why}).",
            "DOMAIN_POLICY": f"{what}: your organisation's Google Workspace policy blocks this app ({why}).",
            "DRIVE_API_DISABLED": "The Google Drive API is not enabled in the Google Cloud project of this app's "
                                  "sign-in client. An administrator must enable it (APIs & Services → Library → "
                                  "Google Drive API).",
            "DOWNLOAD_RESTRICTED": f"{what}: the owner disabled downloading for this file ({why}).",
            "DOWNLOAD_QUOTA_EXCEEDED": f"{what}: this file reached Google's download limit for 24 hours ({why}).",
        }
        if err.category == "backend":
            message = (f"{what}: Google Drive's servers returned an error ({why}) on {retries + 1} attempt(s). "
                       "This is a server error on Google's side, not a permission problem.")
            resolution = RESOLUTION["DRIVE_BACKEND_ERROR"]
        else:
            message = messages.get(code, f"{what}: Google Drive request failed ({why}) after {retries} retries.")
            resolution = RESOLUTION.get(code, "")
        detail = {"operation": op, "http_status": status, "reason": reason, "category": err.category, "code": code,
                  "google_message": err.message, "retries": retries, "resolution": resolution}
        if rec is not None:
            detail["request"] = rec
        return SourceAccessError(code, message, detail)

    def _get_meta(self, item_id: str, what: str, op: str = "get_metadata", strategy: str = "") -> dict:
        if item_id in self._meta:
            return self._meta[item_id]
        kw = dict(fileId=item_id, fields=_FILE_FIELDS, supportsAllDrives=True)
        meta = self._execute(self.service.files().get(**kw), what, op=op, ids=[item_id],
                             desc=describe_request("files.get", kw, strategy))
        self._meta[item_id] = meta
        self._remember(meta)
        return meta

    # ------------------------------------------------------------------ listing strategies
    def strategy_order(self, root: SourceRoot) -> tuple[str, ...]:
        return ORDER_SHARED if root.shared_drive_id else ORDER_MY_DRIVE

    def list_params(self, root: SourceRoot, folder_id: str, strategy: Strategy, token: str | None = None,
                    page_size: int | None = None) -> dict[str, Any]:
        """files.list parameters: one parent, no sorting, no media clauses."""
        p: dict[str, Any] = {"q": f"'{folder_id}' in parents and trashed = false", "corpora": strategy.corpus,
                             "spaces": "drive", "supportsAllDrives": True, "includeItemsFromAllDrives": True,
                             "pageSize": page_size or self.page_size,
                             "fields": f"nextPageToken,incompleteSearch,files({strategy.fields})"}
        if strategy.corpus == "drive":
            p["driveId"] = root.shared_drive_id
        if token:
            p["pageToken"] = token
        return p

    def _list_pages(self, root: SourceRoot, folder_id: str, strategy: Strategy, what: str) -> list[dict]:
        items: list[dict] = []
        token = None
        while True:
            kw = self.list_params(root, folder_id, strategy, token)
            resp = self._execute(self.service.files().list(**kw), what, op="list_folder", ids=[folder_id],
                                 desc=describe_request("files.list", kw, strategy.name))
            page = resp.get("files", [])
            items.extend(page)
            if resp.get("incompleteSearch"):
                self.incomplete_search = True
            token = resp.get("nextPageToken")
            if not token:
                break
            if self.photo_cutoff is not None and page and \
                    sum(1 for m in page if is_media(m.get("mimeType"))) >= self.photo_cutoff * len(page):
                # a photo folder (terrain search): the remaining pages are not listed - reported, not hidden
                self.last_truncated = True
                break
        if strategy.enrich:
            items = [self._enrich(m, what, strategy.name) for m in items]
        return items

    def _enrich(self, meta: dict, what: str, strategy: str) -> dict:
        """Minimal listing: a data file's or shortcut's own metadata (size, checksum, shortcut
        target) is read with files.get. A failure is kept on the item and reported by the caller."""
        mime = meta.get("mimeType")
        if mime == GOOGLE_FOLDER_MIME or is_media(mime) or not meta.get("id"):
            return meta
        try:
            full = self._get_meta(meta["id"], f"{what}: metadata of '{meta.get('name', '')}'", op="get_metadata",
                                  strategy=strategy)
        except SourceAccessError as exc:
            if exc.code in FATAL_CODES:
                raise
            return {**meta, "_error": exc}
        return {**meta, **full}

    def _strategy_failed(self, name: str) -> None:
        self._fails[name] = self._fails.get(name, 0) + 1
        if self._fails[name] >= self.breaker_threshold and name not in self._tripped:
            self._tripped.add(name)
            log.warning("drive strategy disabled diag=%s strategy=%s consecutive_server_errors=%s",
                        self.diag_id or "-", name, self._fails[name])

    def _next_strategy(self, order: tuple[str, ...], after: str) -> str | None:
        rest = order[order.index(after) + 1:]
        return next((n for n in rest if n not in self._tripped), None)

    def _list_folder(self, root: SourceRoot, folder_id: str, what: str) -> list[dict]:
        """Every child of one folder (every page). Strategies are tried in order when one fails
        with a server error or a permission-type refusal; the first that works for the root is the
        default for the run, and a strategy with repeated server errors is switched off."""
        order = self.strategy_order(root)
        start = order.index(self._mode) if self._mode in order else 0
        tried: list[dict] = []
        last: SourceAccessError | None = None
        for name in order[start:]:
            if name in self._tripped:
                tried.append({"mode": name, "http_status": None, "reason": "circuitOpen", "skipped": True})
                continue
            try:
                items = self._list_pages(root, folder_id, STRATEGIES[name], what)
            except SourceAccessError as exc:
                category = exc.detail.get("category")
                tried.append({"mode": name, "http_status": exc.detail.get("http_status"),
                              "reason": exc.detail.get("reason"), "code": exc.code})
                if exc.code in FATAL_CODES or category not in _FALLBACK_CATEGORIES:
                    exc.detail["modes_tried"] = tried
                    raise
                if category == "backend":
                    self._strategy_failed(name)
                nxt = self._next_strategy(order, name)
                rec = exc.detail.get("request")
                if isinstance(rec, dict):
                    rec["fallback"] = nxt
                if nxt:
                    self.counters["fallbacks"] += 1
                    log.warning("drive listing fallback diag=%s from=%s to=%s http=%s reason=%s", self.diag_id or "-",
                                name, nxt, exc.detail.get("http_status"), exc.detail.get("reason") or "-")
                last = exc
                continue
            self._fails[name] = 0
            if self._mode is None:
                self._mode = name
            if tried:
                self.mode_fallbacks.append({"what": what, "used": name, "tried": tried})
            for meta in items:
                self._remember(meta)
            return items
        if last is None:  # every strategy is switched off: no request is sent
            raise SourceAccessError(
                "DRIVE_BACKEND_UNAVAILABLE",
                f"{what}: not listed - Google Drive kept returning server errors for every listing strategy, so "
                "listing was stopped (circuit breaker). This folder is not known to be empty; retry later.",
                {"operation": "list_folder", "category": "backend", "code": "DRIVE_BACKEND_UNAVAILABLE",
                 "http_status": None, "reason": "circuitOpen", "retries": 0, "modes_tried": tried,
                 "circuit_open": True, "resolution": RESOLUTION["DRIVE_BACKEND_UNAVAILABLE"]})
        last.detail["modes_tried"] = tried
        raise last

    def _all_tripped(self, root: SourceRoot) -> bool:
        """Circuit open: every listing strategy for this root is switched off."""
        return all(n in self._tripped for n in self.strategy_order(root))

    def listing_health(self, root: SourceRoot | None = None) -> dict[str, Any]:
        """Request counters and strategy health of this run (report; no IDs or names)."""
        return {"listing_mode": self._mode, "strategies_disabled": sorted(self._tripped),
                "circuit_open": root is not None and self._all_tripped(root), "incomplete_search": self.incomplete_search,
                "requests": dict(self.counters), "failed_requests": [dict(r) for r in self.failed_requests[-50:]]}

    # ------------------------------------------------------------------ API
    def resolve(self, url: str) -> SourceRoot:
        try:
            ref = parse_drive_url(url)
        except InvalidSourceURL as exc:
            raise SourceAccessError("INVALID_URL", str(exc)) from None
        self._reset_run()
        return self._resolve_ref(ref, url)

    def resolve_more(self, url: str) -> SourceRoot:
        try:
            ref = parse_drive_url(url)
        except InvalidSourceURL as exc:
            raise SourceAccessError("INVALID_URL", str(exc)) from None
        return self._resolve_ref(ref, url)

    def folder_ancestors(self, root: SourceRoot, levels: int = 3) -> list[str]:
        names: list[str] = []
        item = root.id
        for _ in range(max(0, levels)):
            try:
                kw = dict(fileId=item, fields="id,parents", supportsAllDrives=True)
                meta = self._execute(self.service.files().get(**kw), "Parent folder", op="get_parents", ids=[item],
                                     desc=describe_request("files.get", kw))
                parents = meta.get("parents") or []
                if not parents:
                    break
                parent = self._get_meta(parents[0], "Parent folder", op="get_parent_name")
            except Exception:  # noqa: BLE001 - a parent the account cannot see: names found so far are used
                break
            if parent.get("mimeType") != GOOGLE_FOLDER_MIME or not parent.get("name"):
                break
            names.append(parent["name"])
            item = parent["id"]
        return names

    def _resolve_ref(self, ref, url: str) -> SourceRoot:
        self._remember_key(ref.id, ref.resource_key)
        try:
            meta = self._get_meta(ref.id, "Source link", op="resolve")
            if meta.get("mimeType") == GOOGLE_SHORTCUT_MIME:
                target = (meta.get("shortcutDetails") or {}).get("targetId")
                if not target:
                    raise SourceAccessError("SHORTCUT_BROKEN", "The link is a shortcut without a target.",
                                            {"operation": "resolve_shortcut", "category": "shortcut",
                                             "code": "SHORTCUT_BROKEN", "resolution": RESOLUTION["SHORTCUT_BROKEN"]})
                meta = self._get_meta(target, "Shortcut target", op="resolve_shortcut")
        except SourceAccessError as exc:
            exc.detail.update(kind="folder" if ref.kind == "folder" else "file", id=ref.id, name="", path="",
                              link=drive_link(ref.id, ref.kind == "folder"), essential=True, final_status="FAILED")
            raise
        kind = "folder" if meta.get("mimeType") == GOOGLE_FOLDER_MIME else "file"
        if ref.kind == "folder" and kind != "folder":
            raise SourceAccessError("NOT_A_FOLDER", "The link points to a file, not a folder")
        return SourceRoot("google_drive", meta["id"], meta.get("name", ""), kind, url, meta.get("driveId"))

    def list_files(self, root: SourceRoot) -> list[SourceFile]:
        if root.kind == "file":
            meta = self._get_meta(root.id, "Source file")
            sf = self._to_source_file(meta, "")
            return [sf] if sf else []
        files: list[SourceFile] = []
        queue: deque[tuple[str, str]] = deque([(root.id, "")])
        seen_folders = {root.id}
        while queue:
            folder_id, path = queue.popleft()
            for meta in self._list_folder(root, folder_id, f"Listing '{path or root.name}'"):
                if isinstance(meta.get("_error"), SourceAccessError):
                    raise meta["_error"]
                mime = meta.get("mimeType")
                if mime == GOOGLE_SHORTCUT_MIME:
                    details = meta.get("shortcutDetails") or {}
                    if details.get("targetMimeType") == GOOGLE_FOLDER_MIME:
                        tid = details.get("targetId")
                        if tid and tid not in seen_folders:
                            seen_folders.add(tid)
                            queue.append((tid, f"{path}/{meta['name']}".strip("/")))
                        continue
                    try:
                        meta = self._get_meta(details.get("targetId") or "", f"Shortcut '{meta.get('name')}'",
                                              op="resolve_shortcut")
                    except SourceAccessError as exc:
                        if exc.code in FATAL_CODES:
                            raise
                        log.warning("Skipping a shortcut (%s)", exc.code)  # no names in logs
                        continue
                    mime = meta.get("mimeType")
                if mime == GOOGLE_FOLDER_MIME:
                    if meta["id"] not in seen_folders:
                        seen_folders.add(meta["id"])
                        queue.append((meta["id"], f"{path}/{meta['name']}".strip("/")))
                    continue
                sf = self._to_source_file(meta, path)
                if sf:
                    files.append(sf)
                if len(files) > self.max_files:
                    raise SourceAccessError("TOO_MANY_FILES",
                                            f"More than {self.max_files} files under the source folder")
        return files

    def list_folder(self, root: SourceRoot, folder_id: str, path: str) -> dict:
        """One folder's direct children (targeted discovery): sub-folders (folder shortcuts by
        their target ID), data files and the number of photos/media. Raises SourceAccessError."""
        out: dict = {"folders": [], "files": [], "media": 0}
        for meta in self._list_folder(root, folder_id, f"Listing '{path or root.name}'"):
            mime = meta.get("mimeType")
            if is_media(mime):
                out["media"] += 1
                continue
            if isinstance(meta.get("_error"), SourceAccessError):
                continue  # minimal listing without metadata: the full listing reports it
            if mime == GOOGLE_FOLDER_MIME:
                out["folders"].append((meta["id"], meta.get("name", "")))
            elif mime == GOOGLE_SHORTCUT_MIME:
                d = meta.get("shortcutDetails") or {}
                if d.get("targetMimeType") == GOOGLE_FOLDER_MIME and d.get("targetId"):
                    out["folders"].append((d["targetId"], meta.get("name", "")))
            else:
                sf = self._to_source_file(meta, path)
                if sf is not None:
                    out["files"].append(sf)
        return out

    def list_tree(self, root: SourceRoot, accept: Callable[[SourceFile], bool],
                  descend: Callable[[str], bool] | None = None, stats: dict | None = None,
                  progress: Callable[[int, int], None] | None = None, scope=None,
                  starts: list[tuple[str, str, int]] | None = None, stop: Callable[[], bool] | None = None,
                  media_cutoff: bool = False) -> list[SourceFile]:
        """Metadata-only recursive listing of a (large) project tree.

        * One folder per Drive request, sequentially, every page (see the module docstring for the
          listing strategies and the circuit breaker); photos, video and audio are dropped here.
        * With a `scope`: priority folders (drilling, drone, raw data...) are listed first,
          administration/budget folders are not entered, and 'other acquisition' folders keep
          only relevant files (discovery/scope.py).
        * Folder shortcuts: the target's own metadata is read (access checked) and the target is
          listed once - never the shortcut ID, no loops; file shortcuts are resolved; resource
          keys are sent where Google requires them.
        * A folder that cannot be listed is recorded in stats['access_issues'] with the exact
          error and skipped - never treated as empty; the rest is still read. Only the root
          folder, or an error that affects every request (expired sign-in, missing scope, API
          disabled), stops the run.
        * Identical copies (same MD5 and size) are read once.
        * `starts` [(folder id, path, tier)]: only these sub-trees are listed (targeted discovery);
          a start folder that cannot be listed is reported, not fatal. `scope.defer(name, path,
          tier)` true: the folder is not listed now but recorded in stats['deferred'] (terrain
          folders, listed after the drillhole model). `stop()` true (stage time budget): the
          listing ends and every folder not listed is reported in stats['unlisted_paths'] -
          never treated as empty. `media_cutoff`: a folder whose listing pages are photos is
          not paged further (stats['photo_folders'])."""
        stats = stats if stats is not None else {}
        stats.update(folders=1 if starts is None else len(starts), items=0, kept=0, skipped_folders=0, shortcuts=0,
                     not_relevant=0, duplicates=0, media_skipped=0, folders_not_listed=0)
        deferred: list[dict] = stats.setdefault("deferred", [])
        unlisted: list[str] = stats.setdefault("unlisted_paths", [])
        photo_folders: list[str] = stats.setdefault("photo_folders", [])
        cutoff_share = float(config.system()["discovery"].get("targeted", {}).get("photo_folder_share", 0.9))
        names: list[str] = stats.setdefault("paths", [])  # folder + unkept file paths (hole IDs in names)
        issues: list[dict] = stats.setdefault("access_issues", [])
        other_skipped: list[str] = stats.setdefault("other_skipped", [])
        dup_paths: list[str] = stats.setdefault("duplicate_paths", [])
        self.mode_fallbacks = stats.setdefault("mode_fallbacks", [])
        self.incomplete_search = False
        if scope is not None:
            descend = scope.descend
        tier_of = (lambda name, parent: scope.tier(name, parent)) if scope is not None else (lambda n, p: 1)
        keep = (lambda sf, tier: scope.keep(sf, tier)) if scope is not None else (lambda sf, tier: accept(sf))
        if root.kind == "file":
            out = [f for f in self.list_files(root) if accept(f)]
            stats["kept"] = len(out)
            return out

        out: list[SourceFile] = []
        if starts is None:
            starts = [(root.id, "", tier_of(root.name, None))]
        paths: dict[str, str] = {}
        tiers: dict[str, int] = {}
        by_tier = [0, 0, 0]
        queues: list[list[str]] = [[], [], []]
        for fid, spath, stier in starts:
            paths[fid], tiers[fid] = spath, stier
            by_tier[stier] += 1
            queues[stier].append(fid)
        seen_folders = set(paths)
        seen_files: set[str] = set()
        seen_content: dict[tuple[str, str], str] = {}
        file_tiers: dict[str, int] = stats.setdefault("file_tiers", {})

        defer = getattr(scope, "defer", None) if scope is not None else None

        def add_folder(fid: str, path: str, parent_tier: int, name: str) -> None:
            seen_folders.add(fid)
            if descend is not None and not descend(path):
                stats["skipped_folders"] += 1
                return
            if defer is not None and defer(name, path, parent_tier):
                deferred.append({"id": fid, "path": path})
                return
            t = tier_of(name, parent_tier)
            paths[fid], tiers[fid] = path, t
            by_tier[t] += 1
            queues[t].append(fid)
            stats["folders"] += 1
            if len(names) < 50000:
                names.append(path)

        def issue(exc: SourceAccessError, kind: str, item_id: str, name: str, path: str, tier: int,
                  folder: bool, **extra) -> None:
            d = dict(exc.detail)
            d.update(kind=kind, id=item_id, name=name, path=path, link=drive_link(item_id, folder),
                     essential=tier == 0, final_status="SKIPPED", message=exc.message, **extra)
            d.setdefault("code", exc.code)
            d.setdefault("resolution", RESOLUTION.get(exc.code, ""))
            issues.append(d)

        pending: list[tuple[dict, str, str, int]] = []  # shortcuts: resolved after the real tree
        deferred: set[str] = set()  # folders whose listing hit a rate limit once

        def keep_or_count(meta: dict, folder_path: str, parent_tier: int) -> None:
            if meta["id"] in seen_files:
                return
            seen_files.add(meta["id"])
            sf = self._to_source_file(meta, folder_path)
            if sf is None:
                return
            if keep(sf, parent_tier):
                content = (meta.get("md5Checksum"), meta.get("size"))
                if content[0] and content in seen_content:  # the same bytes elsewhere: read once
                    stats["duplicates"] += 1
                    if len(dup_paths) < 200:
                        dup_paths.append(f"{sf.full_path} = {seen_content[content]}")
                    return
                if content[0]:
                    seen_content[content] = sf.full_path
                out.append(sf)
                file_tiers[sf.file_id] = parent_tier
                stats["kept"] += 1
                if len(out) > self.max_files:
                    raise SourceAccessError("TOO_MANY_FILES", f"More than {self.max_files} relevant files under the folder")
                return
            if parent_tier == 2 and accept(sf):
                stats["not_relevant"] += 1
                if len(other_skipped) < 200:
                    other_skipped.append(sf.full_path)
            if len(names) < 50000:
                names.append(sf.full_path)

        def resolve_shortcut(sc: dict, path: str, folder_path: str, parent_tier: int) -> None:
            details = sc.get("shortcutDetails") or {}
            target, tmime = details.get("targetId"), details.get("targetMimeType")
            name = sc.get("name", "")
            if not target:
                issue(SourceAccessError("SHORTCUT_BROKEN", f"Shortcut '{path}' has no target.",
                                        {"operation": "resolve_shortcut", "category": "shortcut"}),
                      "shortcut", sc.get("id", ""), name, path, parent_tier, False)
                return
            if target in seen_folders or target in seen_files:
                return  # listed at its real place already, or a loop back to an ancestor
            if tmime == GOOGLE_FOLDER_MIME and descend is not None and not descend(path):
                seen_folders.add(target)
                stats["skipped_folders"] += 1
                return
            try:  # the target's own metadata: proves access and gives its real type - never the shortcut ID
                meta = self._get_meta(target, f"Shortcut '{path}'", op="resolve_shortcut")
            except SourceAccessError as exc:
                if exc.code in FATAL_CODES:
                    raise
                (seen_folders if tmime == GOOGLE_FOLDER_MIME else seen_files).add(target)
                if exc.detail.get("category") in ("permission", "not_found"):
                    exc.detail["category"] = "shortcut"
                issue(exc, "shortcut", target, name, path, parent_tier, tmime == GOOGLE_FOLDER_MIME,
                      shortcut_id=sc.get("id"))
                return
            if meta.get("mimeType") == GOOGLE_FOLDER_MIME:
                add_folder(target, path, parent_tier, name)
            elif meta.get("mimeType") == GOOGLE_SHORTCUT_MIME:
                seen_files.add(target)
                issue(SourceAccessError("SHORTCUT_BROKEN", f"Shortcut '{path}' points to another shortcut.",
                                        {"operation": "resolve_shortcut", "category": "shortcut"}),
                      "shortcut", target, name, path, parent_tier, False)
            else:
                keep_or_count(meta, folder_path, parent_tier)

        self.photo_cutoff = cutoff_share if media_cutoff else None
        start_ids = {fid for fid, _, _ in starts}
        while any(queues) or pending:
            if stop is not None and stop():  # stage time budget: report what was not listed
                for q in queues:
                    for fid in q:
                        unlisted.append(paths.get(fid, ""))
                    q.clear()
                for sc in pending:
                    unlisted.append(sc[1])
                pending.clear()
                stats["folders_not_listed"] += len(unlisted)
                break
            if not any(queues):
                resolve_shortcut(*pending.pop(0))
                continue
            fid = next(q for q in queues if q).pop(0)
            folder_path, parent_tier = paths.get(fid, ""), tiers.get(fid, 1)
            self.last_truncated = False
            try:
                items = self._list_folder(root, fid, f"Listing '{folder_path or root.name}'")
            except SourceAccessError as exc:
                if exc.code in FATAL_CODES:
                    raise
                if exc.detail.get("category") == "rate_limit" and fid not in deferred:
                    deferred.add(fid)  # retried once more after the other folders; then reported
                    queues[parent_tier].append(fid)
                    continue
                if fid == root.id:
                    exc.detail.update(kind="folder", id=fid, name=root.name, path="", essential=True,
                                      link=drive_link(fid, True), final_status="FAILED")
                    raise exc
                stats["folders_not_listed"] += 1
                if fid in start_ids:
                    parent_tier = 0  # a drilling / terrain folder chosen by the plan: essential
                issue(exc, "folder", fid, folder_path.rsplit("/", 1)[-1], folder_path, parent_tier, True)
                continue
            if self.last_truncated:
                photo_folders.append(folder_path)
            for meta in items:
                mime = meta.get("mimeType")
                if is_media(mime):
                    stats["media_skipped"] += 1
                    continue
                stats["items"] += 1
                if stats["items"] > self.max_tree_items:
                    raise SourceAccessError("TOO_MANY_FILES", f"More than {self.max_tree_items} items under the folder")
                path = f"{folder_path}/{meta.get('name', '')}".strip("/")
                if isinstance(meta.get("_error"), SourceAccessError):  # minimal listing: metadata not readable
                    shortcut = mime == GOOGLE_SHORTCUT_MIME
                    issue(meta["_error"], "shortcut" if shortcut else "file", meta.get("id", ""), meta.get("name", ""),
                          path, parent_tier, False)
                    continue
                if mime == GOOGLE_SHORTCUT_MIME:
                    stats["shortcuts"] += 1
                    pending.append((meta, path, folder_path, parent_tier))
                elif mime == GOOGLE_FOLDER_MIME:
                    if meta["id"] not in seen_folders:
                        add_folder(meta["id"], path, parent_tier, meta.get("name", ""))
                else:
                    keep_or_count(meta, folder_path, parent_tier)
            if progress:
                progress(stats["folders"], stats["kept"])
        if progress:
            progress(stats["folders"], stats["kept"])
        self.photo_cutoff = None
        stats.update(self.listing_health(root))
        stats["folders_by_tier"] = by_tier
        return out

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        kw = dict(fileId=source_file.file_id, supportsAllDrives=True)
        request = self.service.files().get_media(**kw)
        request.headers["Range"] = f"bytes={int(start)}-{int(end)}"
        data = self._execute(request, f"Reading '{source_file.full_path}'", op="read_range", ids=[source_file.file_id],
                             desc=describe_request("files.get_media", kw))
        data = bytes(data or b"")
        if len(data) > end - start + 1:  # the server ignored the range header
            data = data[start:end + 1]
        self.counters["bytes"] += len(data)
        return data

    def _to_source_file(self, meta: dict, path: str) -> SourceFile | None:
        mime = meta.get("mimeType", "")
        if mime.startswith("application/vnd.google-apps.") and mime != GOOGLE_SHEET_MIME:
            # Docs, Slides, Forms...: listed in the manifest as non-data via a placeholder entry.
            return SourceFile(meta["id"], meta.get("name", ""), path, mime, None,
                              meta.get("modifiedTime"), meta.get("version"), "drive-version",
                              meta.get("version"))
        if mime == GOOGLE_SHEET_MIME:
            checksum, ctype = f"v{meta.get('version')}", "drive-version"
        else:
            checksum, ctype = meta.get("md5Checksum"), "md5" if meta.get("md5Checksum") else None
        size = int(meta["size"]) if meta.get("size") else None
        return SourceFile(meta["id"], meta.get("name", ""), path, mime, size, meta.get("modifiedTime"),
                          checksum, ctype, meta.get("version"))

    def fetch(self, source_file: SourceFile) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        if source_file.size and source_file.size > self.max_bytes:
            raise SourceAccessError("FILE_TOO_LARGE",
                                    f"{source_file.full_path} exceeds the configured size limit")
        what = f"Downloading '{source_file.full_path}'"
        sheet = source_file.mime_type == GOOGLE_SHEET_MIME
        kw = (dict(fileId=source_file.file_id, mimeType=self.export_mime) if sheet
              else dict(fileId=source_file.file_id, supportsAllDrives=True))
        desc = describe_request("files.export_media" if sheet else "files.get_media", kw)
        attempt, waited = 0, 0.0
        while True:
            files = self.service.files()
            request = files.export_media(**kw) if sheet else files.get_media(**kw)
            self._apply_keys(request, [source_file.file_id])
            buf = io.BytesIO()
            self._throttle()
            started = time.monotonic()
            try:
                self.counters["requests"] += 1
                downloader = MediaIoBaseDownload(buf, request, chunksize=8 * 1024 * 1024)
                done = False
                while not done:
                    _, done = downloader.next_chunk(num_retries=0)
                    if buf.tell() > self.max_bytes:
                        raise SourceAccessError("FILE_TOO_LARGE", f"{source_file.full_path} exceeds the size limit")
                self.timers["request_s"] += time.monotonic() - started
                self.counters["downloads"] += 1
                self.counters["bytes"] += buf.tell()
                return buf.getvalue()
            except SourceAccessError:
                self.timers["request_s"] += time.monotonic() - started
                raise
            except Exception as exc:
                self.timers["request_s"] += time.monotonic() - started
                ms = int((time.monotonic() - started) * 1000)
                err = classify(exc)
                self._note_error(err)
                retry, limit = self._may_retry(err, attempt, waited)
                rec = self._record(desc, err, exc, "download", attempt, limit, ms, "retry" if retry else "give_up")
                if retry:
                    waited += self._wait(attempt, err)
                    attempt += 1
                    continue
                raise self._error(err, what, "download", attempt, rec) from None
