"""Google Drive connector (read-only).

Authentication, either:
  * the signed-in user's own Google OAuth access token (drive.readonly) - the user sees
    exactly the folders their Google account can open; or
  * an approved read-only service account (GOOGLE_SERVICE_ACCOUNT_JSON secret) - folders must
    be shared with the service account's e-mail.
A Drive link by itself grants nothing: access is always checked by Google. The connector has
no code path that writes to Drive. File content is downloaded into memory only.
"""

from __future__ import annotations

import io
import json
import logging
import os
import time
from collections import deque
from typing import Any, Callable

from .. import config
from ..models import (GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, GOOGLE_SHORTCUT_MIME, SourceFile,
                      SourceRoot)
from .base import SourceAccessError, SourceConnector
from .urls import InvalidSourceURL, parse_drive_url

log = logging.getLogger(__name__)

READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
_FILE_FIELDS = ("id,name,mimeType,size,md5Checksum,modifiedTime,version,parents,driveId,"
                "shortcutDetails(targetId,targetMimeType),capabilities(canDownload)")


# Photos, scans and media are never data for the model: excluded by the listing query itself.
_MEDIA_MIMES = ("image/jpeg", "image/png", "image/heic", "image/heif", "image/gif", "image/bmp", "image/webp",
                "image/x-adobe-dng", "image/x-canon-cr2", "image/x-nikon-nef", "image/x-sony-arw")


def _http_status(exc: Exception) -> int | None:
    resp = getattr(exc, "resp", None)
    status = getattr(resp, "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


class GoogleDriveConnector(SourceConnector):
    source_type = "google_drive"

    def __init__(self, service: Any, service_account_email: str | None = None,
                 retries: int | None = None, sleep: Callable[[float], None] = time.sleep,
                 user_email: str | None = None):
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
        self.retries = int(retries if retries is not None else cfg.get("retries", 5))
        self.page_size = int(cfg.get("page_size", 1000))
        self.max_files = int(cfg.get("max_files", 20000))
        self.max_bytes = int(float(cfg.get("max_file_mb", 250)) * 1024 * 1024)
        self.export_mime = cfg.get("google_sheet_export_mime")
        self.tree_batch = int(cfg.get("tree_batch_folders", 40))
        self.max_tree_items = int(cfg.get("max_tree_items", 100000))
        self._sleep = sleep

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

    # ------------------------------------------------------------------ helpers
    def _execute(self, request: Any, what: str) -> Any:
        delay = 1.0
        for attempt in range(self.retries + 1):
            try:
                return request.execute(num_retries=0)
            except Exception as exc:  # googleapiclient.errors.HttpError and transport errors
                status = _http_status(exc)
                if status in (404,):
                    raise SourceAccessError(
                        "NOT_FOUND",
                        f"{what}: the folder was not found, or {self.identity} has no access to it. "
                        f"{self.share_hint}") from None
                if status == 401:
                    raise SourceAccessError(
                        "AUTH_EXPIRED", "Google sign-in has expired. Sign in again, then retry.") from None
                if status == 403 and self._api_disabled(exc):
                    raise SourceAccessError(
                        "DRIVE_API_DISABLED",
                        "The Google Drive API is not enabled in the Google Cloud project of this app's sign-in "
                        "client. An administrator must enable it (APIs & Services → Library → Google Drive "
                        "API).") from None
                if status == 403 and not self._is_rate_limit(exc):
                    raise SourceAccessError(
                        "ACCESS_DENIED",
                        f"{what}: access denied for {self.identity}. {self.share_hint}") from None
                retryable = status in (429, 500, 502, 503, 504) or status is None or self._is_rate_limit(exc)
                if not retryable or attempt >= self.retries:
                    raise SourceAccessError("DRIVE_ERROR",
                                            f"{what}: Google Drive request failed (HTTP {status}).") from None
                log.warning("Drive request retry %s/%s (HTTP %s)", attempt + 1, self.retries, status)  # no names in logs
                self._sleep(delay)
                delay = min(delay * 2, 30.0)
        raise SourceAccessError("DRIVE_ERROR", f"{what}: retries exhausted")

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        text = str(getattr(exc, "content", b"") or b"")
        return "rateLimitExceeded" in text or "userRateLimitExceeded" in text

    @staticmethod
    def _api_disabled(exc: Exception) -> bool:
        text = str(getattr(exc, "content", b"") or b"")
        return "accessNotConfigured" in text or "SERVICE_DISABLED" in text

    # ------------------------------------------------------------------ API
    def resolve(self, url: str) -> SourceRoot:
        try:
            ref = parse_drive_url(url)
        except InvalidSourceURL as exc:
            raise SourceAccessError("INVALID_URL", str(exc)) from None
        meta = self._execute(
            self.service.files().get(fileId=ref.id, fields=_FILE_FIELDS, supportsAllDrives=True),
            "Source link")
        if meta.get("mimeType") == GOOGLE_SHORTCUT_MIME:
            target = (meta.get("shortcutDetails") or {}).get("targetId")
            meta = self._execute(
                self.service.files().get(fileId=target, fields=_FILE_FIELDS, supportsAllDrives=True),
                "Shortcut target")
        kind = "folder" if meta.get("mimeType") == GOOGLE_FOLDER_MIME else "file"
        if ref.kind == "folder" and kind != "folder":
            raise SourceAccessError("NOT_A_FOLDER", "The link points to a file, not a folder")
        return SourceRoot("google_drive", meta["id"], meta.get("name", ""), kind, url, meta.get("driveId"))

    def list_files(self, root: SourceRoot) -> list[SourceFile]:
        if root.kind == "file":
            meta = self._execute(
                self.service.files().get(fileId=root.id, fields=_FILE_FIELDS, supportsAllDrives=True),
                "Source file")
            sf = self._to_source_file(meta, "")
            return [sf] if sf else []

        files: list[SourceFile] = []
        queue: deque[tuple[str, str]] = deque([(root.id, "")])
        seen_folders = {root.id}
        while queue:
            folder_id, path = queue.popleft()
            token = None
            while True:
                kwargs = dict(q=f"'{folder_id}' in parents and trashed = false",
                              fields=f"nextPageToken, files({_FILE_FIELDS})",
                              pageSize=self.page_size, supportsAllDrives=True,
                              includeItemsFromAllDrives=True, pageToken=token)
                if root.shared_drive_id:
                    kwargs.update(corpora="drive", driveId=root.shared_drive_id)
                resp = self._execute(self.service.files().list(**kwargs), f"Listing '{path or root.name}'")
                for meta in resp.get("files", []):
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
                            meta = self._execute(self.service.files().get(
                                fileId=details.get("targetId"), fields=_FILE_FIELDS,
                                supportsAllDrives=True), f"Shortcut '{meta.get('name')}'")
                        except SourceAccessError as exc:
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
                token = resp.get("nextPageToken")
                if not token:
                    break
        return files

    def list_tree(self, root: SourceRoot, accept: Callable[[SourceFile], bool],
                  descend: Callable[[str], bool] | None = None, stats: dict | None = None,
                  progress: Callable[[int, int], None] | None = None) -> list[SourceFile]:
        """Metadata-only recursive listing of a (large) project tree, keeping the files `accept`
        keeps. Many folders are listed per request ('a' in parents or 'b' in parents ...), photos,
        video and audio are excluded by the query itself, folders for which `descend(path)` is
        false are not entered, folder shortcuts are followed and file shortcuts resolved, and every
        folder and file is visited once (no shortcut loops, no duplicates)."""
        stats = stats if stats is not None else {}
        stats.update(folders=1, items=0, kept=0, skipped_folders=0, shortcuts=0)
        names: list[str] = stats.setdefault("paths", [])  # folder + unkept file paths (hole IDs in names)
        if root.kind == "file":
            out = [f for f in self.list_files(root) if accept(f)]
            stats["kept"] = len(out)
            return out
        out: list[SourceFile] = []
        paths: dict[str, str] = {root.id: ""}
        frontier: list[str] = [root.id]
        seen_folders = {root.id}
        seen_files: set[str] = set()
        media = " and ".join(f"mimeType != '{m}'" for m in _MEDIA_MIMES)
        while frontier:
            batch, frontier = frontier[:self.tree_batch], frontier[self.tree_batch:]
            in_batch = set(batch)
            q = ("(" + " or ".join(f"'{fid}' in parents" for fid in batch) + ") and trashed = false and "
                 "not mimeType contains 'video/' and not mimeType contains 'audio/' and " + media)
            token = None
            while True:
                kwargs = dict(q=q, fields=f"nextPageToken, files({_FILE_FIELDS})", pageSize=self.page_size,
                              supportsAllDrives=True, includeItemsFromAllDrives=True, pageToken=token)
                if root.shared_drive_id:
                    kwargs.update(corpora="drive", driveId=root.shared_drive_id)
                resp = self._execute(self.service.files().list(**kwargs), f"Listing '{root.name}'")
                for meta in resp.get("files", []):
                    stats["items"] += 1
                    if stats["items"] > self.max_tree_items:
                        raise SourceAccessError("TOO_MANY_FILES",
                                                f"More than {self.max_tree_items} items under the folder")
                    parent = next((p for p in meta.get("parents") or [] if p in in_batch), batch[0])
                    folder_path = paths.get(parent, "")
                    path = f"{folder_path}/{meta.get('name', '')}".strip("/")
                    mime = meta.get("mimeType")
                    if mime == GOOGLE_SHORTCUT_MIME:
                        stats["shortcuts"] += 1
                        details = meta.get("shortcutDetails") or {}
                        target = details.get("targetId")
                        if details.get("targetMimeType") != GOOGLE_FOLDER_MIME:
                            if not target or target in seen_files:
                                continue
                            try:
                                meta = self._execute(self.service.files().get(
                                    fileId=target, fields=_FILE_FIELDS, supportsAllDrives=True), "Shortcut")
                            except SourceAccessError as exc:
                                log.warning("Skipping a shortcut (%s)", exc.code)  # no names in logs
                                continue
                            mime = meta.get("mimeType")
                    else:
                        target = meta["id"] if mime == GOOGLE_FOLDER_MIME else None
                    if mime == GOOGLE_FOLDER_MIME or (mime == GOOGLE_SHORTCUT_MIME and target):
                        if target and target not in seen_folders:
                            seen_folders.add(target)
                            if descend is not None and not descend(path):
                                stats["skipped_folders"] += 1
                                continue
                            paths[target] = path
                            frontier.append(target)
                            stats["folders"] += 1
                            if len(names) < 50000:
                                names.append(path)
                        continue
                    if meta["id"] in seen_files:
                        continue
                    seen_files.add(meta["id"])
                    sf = self._to_source_file(meta, folder_path)
                    if sf and accept(sf):
                        out.append(sf)
                        stats["kept"] += 1
                        if len(out) > self.max_files:
                            raise SourceAccessError("TOO_MANY_FILES",
                                                    f"More than {self.max_files} relevant files under the folder")
                    elif sf and len(names) < 50000:
                        names.append(sf.full_path)
                token = resp.get("nextPageToken")
                if not token:
                    break
            if progress:
                progress(stats["folders"], stats["kept"])
        return out

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        request = self.service.files().get_media(fileId=source_file.file_id, supportsAllDrives=True)
        request.headers["Range"] = f"bytes={int(start)}-{int(end)}"
        data = self._execute(request, "Reading a raster file")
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
        if source_file.mime_type == GOOGLE_SHEET_MIME:
            request = self.service.files().export_media(fileId=source_file.file_id, mimeType=self.export_mime)
        else:
            request = self.service.files().get_media(fileId=source_file.file_id, supportsAllDrives=True)
        buf = io.BytesIO()
        delay = 1.0
        for attempt in range(self.retries + 1):
            try:
                buf.seek(0)
                buf.truncate()
                downloader = MediaIoBaseDownload(buf, request, chunksize=8 * 1024 * 1024)
                done = False
                while not done:
                    _, done = downloader.next_chunk(num_retries=0)
                    if buf.tell() > self.max_bytes:
                        raise SourceAccessError("FILE_TOO_LARGE",
                                                f"{source_file.full_path} exceeds the size limit")
                return buf.getvalue()
            except SourceAccessError:
                raise
            except Exception as exc:
                status = _http_status(exc)
                if status in (401, 403, 404) and not self._is_rate_limit(exc):
                    raise SourceAccessError("ACCESS_DENIED",
                                            f"Cannot download {source_file.full_path} (HTTP {status})") from None
                if attempt >= self.retries:
                    raise SourceAccessError("DRIVE_ERROR",
                                            f"Download failed for {source_file.full_path} (HTTP {status})") from None
                self._sleep(delay)
                delay = min(delay * 2, 30.0)
        raise SourceAccessError("DRIVE_ERROR", "retries exhausted")
