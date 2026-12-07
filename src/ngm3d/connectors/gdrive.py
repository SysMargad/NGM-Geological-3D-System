"""Google Drive connector (read-only).

Authentication, either:
  * the signed-in user's own Google OAuth access token (drive.readonly) - the user sees
    exactly the folders their Google account can open; or
  * an approved read-only service account (GOOGLE_SERVICE_ACCOUNT_JSON secret) - folders must
    be shared with the service account's e-mail.
A Drive link by itself grants nothing: access is always checked by Google. The connector has
no code path that writes to Drive. File content is downloaded into memory only.

Errors are classified by HTTP status AND Google reason (connectors/drive_errors.py): a rate
limit is retried with backoff and never reported as a permission problem; a folder that stays
inaccessible is recorded with its exact error and the rest of the project is still read.
"""

from __future__ import annotations

import io
import json
import logging
import os
import random
import time
from collections import deque
from typing import Any, Callable

from .. import config
from ..models import (GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, GOOGLE_SHORTCUT_MIME, SourceFile,
                      SourceRoot)
from .base import SourceAccessError, SourceConnector
from .drive_errors import FATAL_CODES, RESOLUTION, DriveError, classify, drive_link
from .drive_errors import http_status as _http_status  # noqa: F401  (kept for callers)
from .urls import InvalidSourceURL, parse_drive_url

log = logging.getLogger(__name__)

READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
RESOURCE_KEY_HEADER = "X-Goog-Drive-Resource-Keys"
_FILE_FIELDS = ("id,name,mimeType,size,md5Checksum,modifiedTime,version,parents,driveId,resourceKey,"
                "shortcutDetails(targetId,targetMimeType,targetResourceKey),capabilities(canDownload,canListChildren)")

# Photos, scans and media are never data for the model: excluded by the listing query itself.
_MEDIA_MIMES = ("image/jpeg", "image/png", "image/heic", "image/heif", "image/gif", "image/bmp", "image/webp",
                "image/x-adobe-dng", "image/x-canon-cr2", "image/x-nikon-nef", "image/x-sony-arw")
_MEDIA_Q = (" and not mimeType contains 'video/' and not mimeType contains 'audio/' and "
            + " and ".join(f"mimeType != '{m}'" for m in _MEDIA_MIMES))

# How children of a folder are listed. A folder in a shared drive can be opened by a Viewer who
# is NOT a member of that shared drive (folder-level sharing); `corpora=drive&driveId=...` can
# be refused for such a user, so it is tried last. A mode that fails with a permission-type
# error is followed by the next one; the error of every mode tried is kept for the report.
_MODES_SHARED = ("allDrives", "user", "drive")
_MODES_MY_DRIVE = ("user", "allDrives")
_FALLBACK_CATEGORIES = {"permission", "shared_drive", "not_found"}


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
        self.retries = int(retries if retries is not None else cfg.get("retries", 6))
        self.page_size = int(cfg.get("page_size", 1000))
        self.max_files = int(cfg.get("max_files", 20000))
        self.max_bytes = int(float(cfg.get("max_file_mb", 250)) * 1024 * 1024)
        self.export_mime = cfg.get("google_sheet_export_mime")
        self.tree_batch = int(cfg.get("tree_batch_folders", 40))
        self.max_tree_items = int(cfg.get("max_tree_items", 100000))
        self.backoff_base = float(cfg.get("backoff_base_s", 1.0))
        self.backoff_max = float(cfg.get("backoff_max_s", 32))
        self.retry_budget = float(cfg.get("retry_budget_s", 120))
        self.min_interval = float(cfg.get("min_request_interval_ms", 40)) / 1000.0
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._last_request = 0.0
        # session-only, per run: metadata of items already fetched and resource keys seen
        self._meta: dict[str, dict] = {}
        self._rkeys: dict[str, str] = {}
        self._mode: str | None = None
        self.counters = {"requests": 0, "retries": 0, "rate_limited": 0}
        self.mode_fallbacks: list[dict] = []
        self.incomplete_search = False
        self.run_retry_budget = float(cfg.get("run_retry_budget_s", 300))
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
    def from_access_token(cls, access_token: str, user_email: str) -> "GoogleDriveConnector":
        """Connector acting as the signed-in user (OAuth access token with drive.readonly).
        The token stays in server memory; it is never logged, stored or sent to the browser."""
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        if not access_token:
            raise SourceAccessError("NOT_SIGNED_IN", "Sign in with Google to read Drive folders.")
        creds = Credentials(token=access_token, scopes=config.system()["google_drive"]["scopes"])
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return cls(service, user_email=user_email)

    # ------------------------------------------------------------------ requests
    def _throttle(self) -> None:
        wait = self._last_request + self.min_interval - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last_request = time.monotonic()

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

    def _execute(self, request: Any, what: str, op: str = "request", ids=()) -> Any:
        """Run one Drive request with bounded retries. Raises SourceAccessError whose `detail`
        holds the actual HTTP status, Google reason and message, operation and retry count."""
        self._apply_keys(request, ids)
        attempt, waited = 0, 0.0
        while True:
            self._throttle()
            try:
                self.counters["requests"] += 1
                return request.execute(num_retries=0)
            except Exception as exc:  # googleapiclient.errors.HttpError and transport errors
                err = classify(exc)
                if err.category == "rate_limit":
                    self.counters["rate_limited"] += 1
                    self.min_interval = min(1.0, max(self.min_interval * 2, 0.25))  # slow down for the rest
                if (err.retryable and attempt < self.retries and waited < self.retry_budget
                        and self._waited_total < self.run_retry_budget):
                    delay = self._backoff(attempt, err.retry_after)
                    self._waited_total += delay
                    # status and reason codes only: no names, links or IDs in logs
                    log.warning("Drive request retry %s/%s (HTTP %s %s)", attempt + 1, self.retries,
                                err.http_status, err.reason)
                    self._sleep(delay)
                    waited += delay
                    attempt += 1
                    self.counters["retries"] += 1
                    continue
                raise self._error(err, what, op, attempt) from None

    def _error(self, err: DriveError, what: str, op: str, retries: int) -> SourceAccessError:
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
        message = messages.get(code, f"{what}: Google Drive request failed ({why}) after {retries} retries.")
        detail = {"operation": op, "http_status": status, "reason": reason, "category": err.category, "code": code,
                  "google_message": err.message, "retries": retries, "resolution": RESOLUTION.get(code, "")}
        return SourceAccessError(code, message, detail)

    def _get_meta(self, item_id: str, what: str, op: str = "get_metadata") -> dict:
        if item_id in self._meta:
            return self._meta[item_id]
        meta = self._execute(self.service.files().get(fileId=item_id, fields=_FILE_FIELDS, supportsAllDrives=True),
                             what, op=op, ids=[item_id])
        self._meta[item_id] = meta
        self._remember(meta)
        return meta

    # ------------------------------------------------------------------ listing modes
    def _modes(self, root: SourceRoot) -> tuple[str, ...]:
        return _MODES_SHARED if root.shared_drive_id else _MODES_MY_DRIVE

    @staticmethod
    def _mode_params(root: SourceRoot, mode: str) -> dict:
        p: dict[str, Any] = {"supportsAllDrives": True, "includeItemsFromAllDrives": True}
        if mode == "allDrives":
            p["corpora"] = "allDrives"
        elif mode == "drive":
            p.update(corpora="drive", driveId=root.shared_drive_id)
        return p  # "user": the default corpus

    def _list_children(self, root: SourceRoot, parents: list[str], what: str, extra_q: str = "") -> list[dict]:
        """All items whose parent is one of `parents` (every page). Listing modes are tried in
        order when one is refused with a permission-type error; the first mode that works for
        the root becomes the default for the run."""
        q = "(" + " or ".join(f"'{p}' in parents" for p in parents) + ") and trashed = false" + extra_q
        modes = self._modes(root)
        start = modes.index(self._mode) if self._mode in modes else 0
        tried: list[dict] = []
        last: SourceAccessError | None = None
        for mode in modes[start:]:
            items: list[dict] = []
            token = None
            try:
                while True:
                    kwargs = dict(q=q, fields=f"nextPageToken, incompleteSearch, files({_FILE_FIELDS})",
                                  pageSize=self.page_size, pageToken=token, **self._mode_params(root, mode))
                    resp = self._execute(self.service.files().list(**kwargs), what, op="list_folder", ids=parents)
                    items.extend(resp.get("files", []))
                    if resp.get("incompleteSearch"):
                        self.incomplete_search = True
                    token = resp.get("nextPageToken")
                    if not token:
                        break
            except SourceAccessError as exc:
                tried.append({"mode": mode, "http_status": exc.detail.get("http_status"),
                              "reason": exc.detail.get("reason")})
                if exc.code in FATAL_CODES or exc.detail.get("category") not in _FALLBACK_CATEGORIES:
                    exc.detail["modes_tried"] = tried
                    raise
                last = exc
                continue
            if self._mode is None:
                self._mode = mode
            if tried:
                self.mode_fallbacks.append({"what": what, "used": mode, "tried": tried})
            for meta in items:
                self._remember(meta)
            return items
        assert last is not None
        last.detail["modes_tried"] = tried
        raise last

    # ------------------------------------------------------------------ API
    def resolve(self, url: str) -> SourceRoot:
        try:
            ref = parse_drive_url(url)
        except InvalidSourceURL as exc:
            raise SourceAccessError("INVALID_URL", str(exc)) from None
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
        self.mode_fallbacks: list[dict] = []
        files: list[SourceFile] = []
        queue: deque[tuple[str, str]] = deque([(root.id, "")])
        seen_folders = {root.id}
        while queue:
            folder_id, path = queue.popleft()
            for meta in self._list_children(root, [folder_id], f"Listing '{path or root.name}'"):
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

    def list_tree(self, root: SourceRoot, accept: Callable[[SourceFile], bool],
                  descend: Callable[[str], bool] | None = None, stats: dict | None = None,
                  progress: Callable[[int, int], None] | None = None, scope=None) -> list[SourceFile]:
        """Metadata-only recursive listing of a (large) project tree.

        * Many folders per Drive request ('a' in parents or 'b' in parents ...), every page;
          photos, video and audio excluded by the query itself.
        * With a `scope`: priority folders (drilling, drone, raw data...) are listed first,
          administration/budget folders are not entered, and 'other acquisition' folders keep
          only relevant files (discovery/scope.py).
        * Folder shortcuts: the target's own metadata is read (access checked) and the target is
          listed once - never the shortcut ID, no loops; file shortcuts are resolved; resource
          keys are sent where Google requires them.
        * A folder that cannot be listed after retries and listing-mode fallbacks is recorded in
          stats['access_issues'] with the exact error and skipped; the rest is still read. Only
          the root folder, or an error that affects every request (expired sign-in, missing scope,
          API disabled), stops the run.
        * Identical copies (same MD5 and size) are read once."""
        stats = stats if stats is not None else {}
        stats.update(folders=1, items=0, kept=0, skipped_folders=0, shortcuts=0, not_relevant=0, duplicates=0)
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
        paths: dict[str, str] = {root.id: ""}
        tiers: dict[str, int] = {root.id: tier_of(root.name, None)}
        by_tier = [0, 0, 0]
        by_tier[tiers[root.id]] += 1
        queues: list[list[str]] = [[], [], []]
        queues[tiers[root.id]].append(root.id)
        isolated: set[str] = set()  # folders re-listed one by one after their batch failed
        seen_folders = {root.id}
        seen_files: set[str] = set()
        seen_content: dict[tuple[str, str], str] = {}
        file_tiers: dict[str, int] = stats.setdefault("file_tiers", {})

        def next_batch() -> list[str]:
            for q in queues:
                if not q:
                    continue
                if q[0] in isolated:
                    return [q.pop(0)]
                batch = []
                while q and len(batch) < self.tree_batch and q[0] not in isolated:
                    batch.append(q.pop(0))
                return batch
            return []

        def add_folder(fid: str, path: str, parent_tier: int, name: str) -> None:
            seen_folders.add(fid)
            if descend is not None and not descend(path):
                stats["skipped_folders"] += 1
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

        while any(queues) or pending:
            if not any(queues):
                resolve_shortcut(*pending.pop(0))
                continue
            batch = next_batch()
            first = paths.get(batch[0], "")
            what = f"Listing '{first or root.name}'" + (f" and {len(batch) - 1} more folders" if len(batch) > 1 else "")
            try:
                items = self._list_children(root, batch, what, _MEDIA_Q)
            except SourceAccessError as exc:
                if exc.code in FATAL_CODES:
                    raise
                if exc.detail.get("category") in ("rate_limit", "backend"):
                    # retried once more after the other folders; then reported, not split (bounded time)
                    again = [f for f in batch if f not in deferred]
                    for f in again:
                        deferred.add(f)
                        queues[tiers[f]].append(f)
                    failed = [f for f in batch if f not in again]
                elif len(batch) > 1:  # find the folder(s) at fault: list this batch one folder at a time
                    isolated.update(batch)
                    queues[tiers[batch[0]]][0:0] = batch
                    continue
                else:
                    failed = batch
                for fid in failed:
                    if fid == root.id:
                        exc.detail.update(kind="folder", id=fid, name=root.name, path="", essential=True,
                                          link=drive_link(fid, True), final_status="FAILED")
                        raise exc
                    issue(exc, "folder", fid, paths.get(fid, "").rsplit("/", 1)[-1], paths.get(fid, ""),
                          tiers.get(fid, 1), True)
                continue
            in_batch = set(batch)
            for meta in items:
                stats["items"] += 1
                if stats["items"] > self.max_tree_items:
                    raise SourceAccessError("TOO_MANY_FILES", f"More than {self.max_tree_items} items under the folder")
                parent = next((p for p in meta.get("parents") or [] if p in in_batch), batch[0])
                folder_path, parent_tier = paths.get(parent, ""), tiers.get(parent, 1)
                path = f"{folder_path}/{meta.get('name', '')}".strip("/")
                mime = meta.get("mimeType")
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
        stats["listing_mode"] = self._mode
        stats["folders_by_tier"] = by_tier
        stats["incomplete_search"] = self.incomplete_search
        stats["requests"] = dict(self.counters)
        return out

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        request = self.service.files().get_media(fileId=source_file.file_id, supportsAllDrives=True)
        request.headers["Range"] = f"bytes={int(start)}-{int(end)}"
        data = self._execute(request, f"Reading '{source_file.full_path}'", op="read_range", ids=[source_file.file_id])
        data = bytes(data or b"")
        if len(data) > end - start + 1:  # the server ignored the range header
            data = data[start:end + 1]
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
        attempt, waited = 0, 0.0
        while True:
            if source_file.mime_type == GOOGLE_SHEET_MIME:
                request = self.service.files().export_media(fileId=source_file.file_id, mimeType=self.export_mime)
            else:
                request = self.service.files().get_media(fileId=source_file.file_id, supportsAllDrives=True)
            self._apply_keys(request, [source_file.file_id])
            buf = io.BytesIO()
            self._throttle()
            try:
                self.counters["requests"] += 1
                downloader = MediaIoBaseDownload(buf, request, chunksize=8 * 1024 * 1024)
                done = False
                while not done:
                    _, done = downloader.next_chunk(num_retries=0)
                    if buf.tell() > self.max_bytes:
                        raise SourceAccessError("FILE_TOO_LARGE", f"{source_file.full_path} exceeds the size limit")
                return buf.getvalue()
            except SourceAccessError:
                raise
            except Exception as exc:
                err = classify(exc)
                if err.category == "rate_limit":
                    self.counters["rate_limited"] += 1
                if (err.retryable and attempt < self.retries and waited < self.retry_budget
                        and self._waited_total < self.run_retry_budget):
                    delay = self._backoff(attempt, err.retry_after)
                    self._waited_total += delay
                    log.warning("Drive download retry %s/%s (HTTP %s %s)", attempt + 1, self.retries,
                                err.http_status, err.reason)
                    self._sleep(delay)
                    waited += delay
                    attempt += 1
                    self.counters["retries"] += 1
                    continue
                raise self._error(err, what, "download", attempt) from None
