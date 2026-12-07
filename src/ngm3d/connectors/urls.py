"""Google Drive URL parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

_ID = r"[A-Za-z0-9_-]{10,}"
_BARE_ID = re.compile(rf"^{_ID}$")
_HOSTS = {"drive.google.com", "docs.google.com"}

_PATH_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"/drive/(?:u/\d+/)?(?:mobile/)?folders/({_ID})"), "folder"),
    (re.compile(rf"/(?:u/\d+/)?folderview"), "folder-query"),
    (re.compile(rf"/file/(?:u/\d+/)?d/({_ID})"), "file"),
    (re.compile(rf"/(?:spreadsheets|document|presentation|forms)/(?:u/\d+/)?d/({_ID})"), "file"),
]


class InvalidSourceURL(ValueError):
    """The input is not a recognisable Google Drive folder/file link."""


@dataclass(frozen=True)
class DriveRef:
    kind: str  # folder | file | unknown (open?id= links: resolved via metadata)
    id: str
    url: str
    resource_key: str | None = None


def parse_drive_url(url: str) -> DriveRef:
    if url is None:
        raise InvalidSourceURL("Empty source URL")
    text = str(url).strip()
    if not text:
        raise InvalidSourceURL("Empty source URL")
    if _BARE_ID.match(text):
        return DriveRef("unknown", text, text)

    parsed = urlparse(text if "://" in text else "https://" + text)
    host = (parsed.hostname or "").lower()
    if host not in _HOSTS:
        raise InvalidSourceURL(f"Not a Google Drive link (host '{host or '?'}')")
    query = parse_qs(parsed.query)
    resource_key = (query.get("resourcekey") or [None])[0]

    for pattern, kind in _PATH_PATTERNS:
        m = pattern.search(parsed.path)
        if not m:
            continue
        if kind == "folder-query":
            qid = (query.get("id") or [None])[0]
            if qid and _BARE_ID.match(qid):
                return DriveRef("folder", qid, text, resource_key)
            continue
        return DriveRef(kind, m.group(1), text, resource_key)

    qid = (query.get("id") or [None])[0]
    if qid and _BARE_ID.match(qid) and parsed.path.rstrip("/") in {"/open", "/uc", "/drive/open"}:
        return DriveRef("unknown", qid, text, resource_key)
    raise InvalidSourceURL("Could not find a Drive folder or file ID in the link")
