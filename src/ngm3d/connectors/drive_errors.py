"""Classification of Google Drive API errors.

The outcome is decided by the actual HTTP status AND the Google error reason, never by the
status alone: an HTTP 403 can be a per-user rate limit, a daily quota, a missing OAuth scope, a
shared-drive membership requirement, a download restriction or a real permission problem, and
each needs a different action. The Google message is kept for the user's own diagnostics panel;
logs receive status and reason codes only (no names, links or IDs)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any

from ..util import scrub_secrets

CATEGORIES = ("permission", "rate_limit", "oauth", "shortcut", "shared_drive", "not_found", "download",
              "api_disabled", "backend", "other")
# codes that make every further request fail: the run stops instead of skipping folders
FATAL_CODES = {"AUTH_EXPIRED", "NOT_SIGNED_IN", "OAUTH_SCOPE", "DRIVE_API_DISABLED", "DOMAIN_POLICY"}
OPERATIONS = ("resolve", "resolve_shortcut", "list_folder", "get_metadata", "download", "read_range")

# (reasons, category, code, retryable) - checked in this order
_RULES: list[tuple[frozenset[str], str, str, bool]] = [
    (frozenset({"accessNotConfigured", "SERVICE_DISABLED"}), "api_disabled", "DRIVE_API_DISABLED", False),
    (frozenset({"userRateLimitExceeded", "rateLimitExceeded", "RATE_LIMIT_EXCEEDED", "sharingRateLimitExceeded"}),
     "rate_limit", "RATE_LIMITED", True),
    (frozenset({"dailyLimitExceeded", "dailyLimitExceededUnreg", "quotaExceeded"}), "rate_limit", "QUOTA_EXCEEDED",
     False),
    (frozenset({"downloadQuotaExceeded"}), "download", "DOWNLOAD_QUOTA_EXCEEDED", False),
    (frozenset({"cannotDownloadFile", "cannotDownloadAbusiveFile"}), "download", "DOWNLOAD_RESTRICTED", False),
    (frozenset({"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficientScopes"}), "oauth",
     "OAUTH_SCOPE", False),
    (frozenset({"authError", "invalidCredentials", "UNAUTHENTICATED", "ACCESS_TOKEN_EXPIRED", "CREDENTIALS_MISSING",
                "required"}), "oauth", "AUTH_EXPIRED", False),
    (frozenset({"appNotAuthorizedToFile", "appNotAuthorizedToChild"}), "oauth", "APP_NOT_AUTHORIZED", False),
    (frozenset({"domainPolicy"}), "oauth", "DOMAIN_POLICY", False),
    (frozenset({"teamDriveMembershipRequired", "sharedDriveMembershipRequired", "teamDriveNotFound",
                "sharedDriveNotFound"}), "shared_drive", "SHARED_DRIVE_ACCESS", False),
    (frozenset({"insufficientFilePermissions", "forbidden"}), "permission", "ACCESS_DENIED", False),
    (frozenset({"notFound", "fileNotFound"}), "not_found", "NOT_FOUND", False),
    (frozenset({"backendError", "internalError", "INTERNAL", "UNAVAILABLE", "BACKEND_ERROR"}), "backend",
     "DRIVE_ERROR", True),
]

RESOLUTION = {
    "ACCESS_DENIED": "Google refused access to this item for the signed-in account. Check in Google Drive that the "
                     "account can open it (Viewer is enough); the owner may have restricted this subfolder.",
    "SHARED_DRIVE_ACCESS": "The request needed shared-drive membership. The app retries with listing modes that "
                           "work with folder-level (Viewer) access; if it still fails, ask the shared drive's manager "
                           "to share the folder with your account or add you to the shared drive as Viewer.",
    "RATE_LIMITED": "Google Drive's per-user request rate limit - not a permission problem. The app already retried "
                    "with backoff; wait 1-2 minutes and press Refresh.",
    "QUOTA_EXCEEDED": "The Google Cloud project's daily Drive API quota is used up. Retry later; an administrator can "
                      "raise the quota in Google Cloud Console.",
    "NOT_FOUND": "The item does not exist or this account cannot see it (Google returns 'not found' in both "
                 "cases). Check the link and the sharing.",
    "AUTH_EXPIRED": "The Google sign-in expired or was revoked. Sign in again, then press Refresh.",
    "OAUTH_SCOPE": "The sign-in did not grant read-only Drive access. Sign out, sign in again and allow "
                   "'See and download your Google Drive files'.",
    "APP_NOT_AUTHORIZED": "Google says this app is not authorised for the file. Sign in again granting Drive "
                          "read-only access.",
    "DOMAIN_POLICY": "Your organisation's Google Workspace policy blocks this app. A Workspace administrator must "
                     "allow it.",
    "DRIVE_API_DISABLED": "The Google Drive API is not enabled in the Google Cloud project of the sign-in client. "
                          "An administrator enables it (APIs & Services -> Library -> Google Drive API).",
    "DOWNLOAD_RESTRICTED": "The owner disabled download/copy for this file. Ask the owner to allow downloading for "
                           "viewers, or to provide an unrestricted copy.",
    "DOWNLOAD_QUOTA_EXCEEDED": "This file was downloaded too often in 24 hours (Google limit). Retry later or use a "
                               "copy of the file.",
    "SHORTCUT_BROKEN": "The shortcut has no target or its target cannot be opened. Replace the shortcut or share the "
                       "target with your account.",
    "DRIVE_ERROR": "Google Drive did not complete the request after the retries. Retry later; if it persists, check "
                   "Google Workspace status.",
    "DRIVE_BACKEND_ERROR": "Google Drive's own servers answered with an error (HTTP 5xx) for every listing strategy "
                           "the app tried - not a permission problem and not caused by this app's data. Run 'Test "
                           "Google Drive connection' to see which request fails, retry later, and if it persists "
                           "report the request ID to Google Workspace support.",
    "DRIVE_BACKEND_UNAVAILABLE": "Listing was stopped after repeated Google Drive server errors (circuit breaker), so "
                                 "identical failing requests are not repeated. These folders were NOT listed - they "
                                 "are not empty. Retry later or run 'Test Google Drive connection'.",
}


@dataclass
class DriveError:
    http_status: int | None
    reason: str
    message: str
    category: str
    code: str
    retryable: bool
    retry_after: float | None = None


def http_status(exc: Exception) -> int | None:
    resp = getattr(exc, "resp", None)
    status = getattr(resp, "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "resp", None)
    value = None
    if resp is not None:
        getter = getattr(resp, "get", None)
        value = getter("retry-after") if callable(getter) else None
    if value in (None, ""):
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:  # HTTP date
        from datetime import datetime, timezone

        return max(0.0, (parsedate_to_datetime(str(value)) - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _body(exc: Exception) -> str:
    content = getattr(exc, "content", b"") or b""
    if isinstance(content, bytes):
        return content.decode("utf-8", "replace")
    return str(content)


def parse_error(exc: Exception) -> tuple[list[str], str, str]:
    """Google reasons (errors[].reason and ErrorInfo details), message and status string."""
    text = _body(exc)
    reasons: list[str] = []
    message = gstatus = ""
    try:
        doc: Any = json.loads(text) if text.strip() else {}
    except ValueError:
        doc = None
    if isinstance(doc, dict):
        err = doc.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or "")
            gstatus = str(err.get("status") or "")
            for e in err.get("errors") or []:
                if isinstance(e, dict) and e.get("reason"):
                    reasons.append(str(e["reason"]))
            for d in err.get("details") or []:
                if isinstance(d, dict) and d.get("reason"):
                    reasons.append(str(d["reason"]))
        elif isinstance(err, str):  # OAuth-style {"error": "invalid_grant", ...}
            reasons.append(err)
            message = str(doc.get("error_description") or "")
    else:
        reasons += re.findall(r'"reason"\s*:\s*"([A-Za-z_]+)"', text)
    if not reasons and getattr(exc, "reason", None) and isinstance(getattr(exc, "reason"), str):
        message = message or str(exc.reason)
    return reasons, message, gstatus


def classify(exc: Exception) -> DriveError:
    if type(exc).__name__ == "RefreshError":  # google.auth: the sign-in could not be renewed (v4.7)
        return DriveError(401, "refreshFailed", "the Google sign-in could not be renewed", "oauth", "AUTH_EXPIRED",
                          False, None)
    status = http_status(exc)
    reasons, message, gstatus = parse_error(exc)
    message = scrub_secrets(message)[:300]
    after = _retry_after(exc)
    for keys, category, code, retryable in _RULES:
        hit = next((r for r in reasons if r in keys), None)
        if hit:
            return DriveError(status, hit, message, category, code, retryable, after)
    reason = reasons[0] if reasons else (gstatus or "")
    if status is None:  # transport error: connection reset, timeout...
        return DriveError(None, reason or type(exc).__name__, message, "backend", "DRIVE_ERROR", True, after)
    if status == 401:
        return DriveError(status, reason, message, "oauth", "AUTH_EXPIRED", False, after)
    if status == 404:
        return DriveError(status, reason, message, "not_found", "NOT_FOUND", False, after)
    if status == 429 or gstatus == "RESOURCE_EXHAUSTED":
        return DriveError(status, reason or "429", message, "rate_limit", "RATE_LIMITED", True, after)
    if status in (500, 502, 503, 504):
        return DriveError(status, reason, message, "backend", "DRIVE_ERROR", True, after)
    # any other status/reason (including a 403 with an unknown reason) is reported as it is -
    # never relabelled as "access denied"
    return DriveError(status, reason, message, "other", "DRIVE_ERROR", False, after)


# ----------------------------------------------------------------------------- request diagnostics
# What is recorded about a failed request - for the server log and the signed-in user's report:
# method, parameter NAMES, corpus, page size, query shape, attempt, duration, Google request ID.
# Never parameter values (folder IDs, names), tokens or response bodies.
_ID_LIKE = re.compile(r"[A-Za-z0-9_-]{20,}")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_URL = re.compile(r"https?://\S+")
_REQUEST_ID_HEADERS = ("x-goog-request-id", "x-request-id", "x-guploader-uploadid", "x-goog-trace-id",
                       "x-cloud-trace-context")


def sanitize_message(text: str | None, limit: int = 160) -> str:
    """A Google error message without IDs, names, e-mail addresses or links (log-safe)."""
    out = _URL.sub("<url>", str(text or ""))
    out = _EMAIL.sub("<email>", out)
    out = _QUOTED.sub("<name>", out)
    out = _ID_LIKE.sub("<id>", out)
    return " ".join(scrub_secrets(out).split())[:limit]


def request_id(exc: Exception) -> str | None:
    """Google's request/trace identifier from the error response headers, if Google sent one."""
    resp = getattr(exc, "resp", None)
    getter = getattr(resp, "get", None)
    if not callable(getter):
        return None
    for name in _REQUEST_ID_HEADERS:
        value = getter(name)
        if value:
            clean = re.sub(r"[^A-Za-z0-9_.:/=-]", "", str(value))[:100]
            if clean:
                return clean
    return None


def describe_request(method: str, kwargs: dict | None = None, strategy: str = "") -> dict[str, Any]:
    """The shape of a Drive request: parameter names and sizes only, never values."""
    kw = {k: v for k, v in (kwargs or {}).items() if v is not None}
    q = str(kw.get("q") or "")
    fields = str(kw.get("fields") or "")
    return {"method": method, "strategy": strategy or None,
            "corpus": kw.get("corpora") or ("user" if method == "files.list" else None),
            "page_size": kw.get("pageSize"), "params": sorted(kw),
            "q_parents": q.count(" in parents"),
            "q_terms": len(re.split(r"\s+(?:and|or)\s+", q)) if q else 0,
            "field_count": len(re.findall(r"[A-Za-z]+", fields))}


def drive_link(item_id: str | None, folder: bool) -> str | None:
    if not item_id or not re.fullmatch(r"[A-Za-z0-9_-]{10,}", item_id):
        return None
    return (f"https://drive.google.com/drive/folders/{item_id}" if folder
            else f"https://drive.google.com/file/d/{item_id}/view")
