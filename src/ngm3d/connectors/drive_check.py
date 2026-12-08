"""Google Drive connection test - for the signed-in user, from the dashboard.

Six independent steps, each with the smallest request that answers one question, so the report
names exactly which Google Drive request fails:

  1 token       the sign-in's token and its read-only scope (from Google's token response)
  2 about       about.get(fields=kind) - the Drive API answers for this sign-in
  3 folder      files.get of the input folder - it exists, is a folder, and where it lives
  4 children    files.list of its immediate children, first page only, as request VARIANTS:
                  minimal          corpora=user, spaces=drive, pageSize=100, files(id,name,mimeType)
                  standard_fields  the field mask this app's import uses (v4.3)
                  shared_drive     corpora=drive with the driveId verified in step 3 (shared drives only)
                  all_drives       corpora=allDrives (comparison)
                  v42_request      the v4.1/v4.2 import request (allDrives, media clauses, wide
                                   field mask, pageSize=1000) - to confirm or rule it out as the cause
  5 subfolder   files.list of one child folder (minimal request)
  6 read_file   the first 64 KiB of one small supported data file, in memory, then discarded

A step runs even when an earlier one failed (where it can). Each request is tried at most twice.
Nothing is stored; the log gets one line per request with codes only (no IDs, names or tokens)."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from .. import config
from ..models import GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, GOOGLE_SHORTCUT_MIME, SourceRoot
from .drive_errors import classify, describe_request, request_id, sanitize_message
from .gdrive import _LIST_FIELDS, _MINIMAL_FIELDS, STRATEGIES, GoogleDriveConnector, Strategy, is_media
from .urls import InvalidSourceURL, parse_drive_url

log = logging.getLogger(__name__)

STEPS = ("token", "about", "folder", "children", "subfolder", "read_file")
VARIANTS = ("minimal", "standard_fields", "shared_drive", "all_drives", "v42_request")
CONCLUSIONS = ("ALL_OK", "TOKEN_INVALID", "API_UNREACHABLE", "FOLDER_UNREADABLE", "LIST_BACKEND_ERROR",
               "LIST_FAILED", "REQUEST_SHAPE", "VARIANT_FAILED", "SUBFOLDER_FAILED", "READ_FAILED", "TIME_BUDGET")

# The v4.1/v4.2 import's listing request, reproduced for one folder for comparison only.
_V42_FIELDS = ("id,name,mimeType,size,md5Checksum,modifiedTime,version,parents,driveId,resourceKey,"
               "shortcutDetails(targetId,targetMimeType,targetResourceKey),capabilities(canDownload,canListChildren)")
_V42_MEDIA = ("image/jpeg", "image/png", "image/heic", "image/heif", "image/gif", "image/bmp", "image/webp",
              "image/x-adobe-dng", "image/x-canon-cr2", "image/x-nikon-nef", "image/x-sony-arw")
_V42_MEDIA_Q = (" and not mimeType contains 'video/' and not mimeType contains 'audio/' and "
                + " and ".join(f"mimeType != '{m}'" for m in _V42_MEDIA))
_FOLDER_FIELDS = "id,name,mimeType,driveId,shortcutDetails(targetId,targetMimeType),capabilities(canListChildren)"

_MESSAGES = {
    "ALL_OK": "Every step succeeded with minimal requests. Run the import now; if it still fails, send the "
              "diagnostic ID of the failed run.",
    "TOKEN_INVALID": "The sign-in token is missing, expired or lacks read-only Drive access. Sign out, sign in "
                     "again and allow Google Drive read access.",
    "API_UNREACHABLE": "The Google Drive API did not answer for this sign-in (step 2). See the HTTP status and "
                       "reason: an expired sign-in, a disabled API or a Google outage.",
    "FOLDER_UNREADABLE": "The folder's own metadata cannot be read (step 3): check the link and that this Google "
                         "account can open the folder.",
    "LIST_BACKEND_ERROR": "Google Drive returns a server error even for the simplest listing of this folder "
                          "(step 4, minimal request) - the cause is on Google's side or in this folder, not in "
                          "this app's request shape. Retry later; if it persists, report the request ID below to "
                          "Google Workspace support.",
    "LIST_FAILED": "The simplest listing of the folder's children failed (step 4); see the HTTP status and reason.",
    "REQUEST_SHAPE": "The minimal request works, but the listing request used by v4.1/v4.2 fails with a Google "
                     "server error - the same kind of error as the failed import, so that request shape is the "
                     "likely cause. v4.3 imports with the minimal request shape and falls back explicitly.",
    "VARIANT_FAILED": "The minimal request works; some other request variants fail (see step 4). The import uses "
                      "the variants that work.",
    "SUBFOLDER_FAILED": "The input folder can be listed but its child folder cannot (step 5) - such folders are "
                        "reported as not listed during the import; the rest is read.",
    "READ_FAILED": "Listing works but reading a data file failed (step 6); see the HTTP status and reason.",
    "TIME_BUDGET": "The test reached its time limit before every step ran; Google Drive is answering slowly.",
}


class _Probe:
    """Runs one request with at most one retry; records the outcome and logs one line."""

    def __init__(self, con: GoogleDriveConnector, diag_id: str, deadline: float):
        self.con, self.diag_id, self.deadline = con, diag_id, deadline
        self.hit_budget = False

    def call(self, step: str, variant: str, make: Callable[[], Any], method: str, kw: dict, ids=(),
             headers: dict | None = None, strategy: str = "") -> tuple[Any, dict]:
        con = self.con
        info: dict[str, Any] = {"status": "OK", "ms": 0, "attempts": 0,
                                "request": describe_request(method, {**kw, **({"Range": 1} if headers else {})},
                                                            strategy)}
        for attempt in range(2):
            if time.monotonic() >= self.deadline:
                info.update(status="SKIPPED", skipped="TIME_BUDGET")
                self.hit_budget = True
                break
            request = make()
            if headers and isinstance(getattr(request, "headers", None), dict):
                request.headers.update(headers)
            con._apply_keys(request, ids)
            con._throttle()
            started = time.monotonic()
            try:
                resp = request.execute(num_retries=0)
            except Exception as exc:  # HttpError and transport errors
                ms = int((time.monotonic() - started) * 1000)
                err = classify(exc)
                info["ms"] += ms
                info["attempts"] = attempt + 1
                info.update(status="FAILED", error={
                    "http_status": err.http_status, "reason": err.reason or None, "category": err.category,
                    "code": err.code, "message": sanitize_message(err.message, 300), "request_id": request_id(exc)})
                if err.retryable and attempt == 0 and time.monotonic() + 1 < self.deadline:
                    con._sleep(min(5.0, max(1.0, err.retry_after or 1.0)))
                    continue
                break
            info["ms"] += int((time.monotonic() - started) * 1000)
            info["attempts"] = attempt + 1
            info["status"] = "OK"
            info.pop("error", None)
            self._log(step, variant, info)
            return resp, info
        self._log(step, variant, info)
        return None, info

    def _log(self, step: str, variant: str, info: dict) -> None:
        r, e = info["request"], info.get("error") or {}
        log.info("drive test diag=%s step=%s variant=%s method=%s strategy=%s corpus=%s page_size=%s params=%s "
                 "q_parents=%s q_terms=%s fields=%s status=%s http=%s reason=%s attempts=%s ms=%s request_id=%s",
                 self.diag_id, step, variant or "-", r["method"], r["strategy"] or "-", r["corpus"] or "-",
                 r["page_size"] or "-", ",".join(r["params"]) or "-", r["q_parents"], r["q_terms"], r["field_count"],
                 info["status"], e.get("http_status", "-"), e.get("reason") or "-", info["attempts"], info["ms"],
                 e.get("request_id") or "-")


def _step(key: str, status: str, detail: str = "", info: dict | None = None, **extra) -> dict[str, Any]:
    out: dict[str, Any] = {"key": key, "status": status, "detail": detail}
    if info is not None:
        out.update(ms=info.get("ms"), attempts=info.get("attempts"), request=info.get("request"),
                   error=info.get("error"))
        if info.get("status") == "SKIPPED":
            out["status"] = "SKIPPED"
            out["detail"] = detail or "time limit of the test reached"
    out.update(extra)
    return out


def _variants(probe: _Probe, con: GoogleDriveConnector, root: SourceRoot, fid: str) -> list[dict]:
    files = con.service.files

    def strategy(name: str, corpus: str, fields: str) -> Strategy:
        return Strategy(name, corpus, fields)
    specs: list[tuple[str, dict | None]] = [
        ("minimal", con.list_params(root, fid, strategy("minimal", "user", _MINIMAL_FIELDS), page_size=100)),
        ("standard_fields", con.list_params(root, fid, STRATEGIES["user"])),
        ("shared_drive", con.list_params(root, fid, strategy("shared_drive", "drive", _MINIMAL_FIELDS), page_size=100)
         if root.shared_drive_id else None),
        ("all_drives", con.list_params(root, fid, strategy("all_drives", "allDrives", _MINIMAL_FIELDS), page_size=100)),
        ("v42_request", {"q": f"'{fid}' in parents and trashed = false" + _V42_MEDIA_Q,
                         "fields": f"nextPageToken, incompleteSearch, files({_V42_FIELDS})", "pageSize": 1000,
                         "supportsAllDrives": True, "includeItemsFromAllDrives": True,
                         **({"corpora": "allDrives"} if root.shared_drive_id else {})}),
    ]
    out = []
    for name, kw in specs:
        if kw is None:
            out.append({"variant": name, "status": "SKIPPED", "detail": "the folder is not in a shared drive"})
            continue
        resp, info = probe.call("children", name, lambda kw=kw: files().list(**kw), "files.list", kw, ids=[fid],
                                strategy=name)
        v = {"variant": name, "status": info["status"], "ms": info["ms"], "attempts": info["attempts"],
             "request": info["request"], "error": info.get("error")}
        if resp is not None:
            items = resp.get("files", [])
            v.update(items=len(items), folders=sum(1 for i in items if i.get("mimeType") == GOOGLE_FOLDER_MIME),
                     more_pages=bool(resp.get("nextPageToken")), incomplete_search=bool(resp.get("incompleteSearch")),
                     _items=items)
        out.append(v)
    return out


def _supported(name: str, mime: str) -> bool:
    if mime == GOOGLE_SHEET_MIME:
        return True
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    cfg = config.system()
    tables = set(cfg["discovery"].get("tabular_extensions", []))
    rasters = set(cfg.get("terrain", {}).get("raster_extensions", []))
    return ext in tables or ext in rasters


def connection_test(con: GoogleDriveConnector, url: str, *, token: dict[str, Any], diag_id: str) -> dict[str, Any]:
    """Run the six steps. `token` is step 1, already decided by the server from the session."""
    cfg = config.system().get("google_drive", {}).get("connection_test", {})
    budget = float(cfg.get("budget_s", 40))
    read_bytes = int(cfg.get("read_bytes", 65536))
    max_file = int(float(cfg.get("max_file_mb", 50)) * 1024 * 1024)
    t0 = time.monotonic()
    con._reset_run()
    con.diag_id = diag_id
    probe = _Probe(con, diag_id, t0 + budget)
    files = con.service.files
    steps: list[dict[str, Any]] = [token]

    # 2 - the Drive API answers for this sign-in
    resp, info = probe.call("about", "", lambda: con.service.about().get(fields="kind"), "about.get",
                            {"fields": "kind"})
    steps.append(_step("about", info["status"], "Google Drive API answered" if resp is not None else "", info))

    # 3 - the input folder's own metadata
    try:
        ref = parse_drive_url(url)
    except InvalidSourceURL as exc:
        steps.append(_step("folder", "FAILED", str(exc), error={"code": "INVALID_URL"}))
        ref = None
    root = None
    if ref is not None:
        con._remember_key(ref.id, ref.resource_key)
        kw = dict(fileId=ref.id, fields=_FOLDER_FIELDS, supportsAllDrives=True)
        meta, info = probe.call("folder", "", lambda: files().get(**kw), "files.get", kw, ids=[ref.id])
        fid, name, drive_id, status, detail = ref.id, "", None, info["status"], ""
        if meta is not None:
            if meta.get("mimeType") == GOOGLE_SHORTCUT_MIME:  # a shortcut to the folder
                fid = (meta.get("shortcutDetails") or {}).get("targetId") or fid
                kw2 = dict(fileId=fid, fields=_FOLDER_FIELDS, supportsAllDrives=True)
                meta, info = probe.call("folder", "shortcut_target", lambda: files().get(**kw2), "files.get", kw2,
                                        ids=[fid])
                status = info["status"]
        if meta is not None:
            name, drive_id = meta.get("name", ""), meta.get("driveId")
            can_list = (meta.get("capabilities") or {}).get("canListChildren")
            if meta.get("mimeType") != GOOGLE_FOLDER_MIME:
                status, detail = "FAILED", f"'{name}' is not a folder"
            else:
                detail = (f"'{name}' - " + ("in a shared drive" if drive_id else "in My Drive or shared with you")
                          + ("" if can_list is not False else " - Google reports that this account cannot list it"))
        steps.append(_step("folder", status, detail, info, shared_drive=bool(drive_id)))
        root = SourceRoot("google_drive", fid, name, "folder", url, drive_id)

    # 4 - immediate children, as request variants
    children: list[dict] = []
    variants: list[dict] = []
    if root is not None:
        variants = _variants(probe, con, root, root.id)
        by = {v["variant"]: v for v in variants}
        minimal = by["minimal"]
        failed = [v["variant"] for v in variants if v["status"] == "FAILED"]
        for name in ("standard_fields", "minimal", "shared_drive", "all_drives"):
            if by.get(name, {}).get("status") == "OK":
                children = by[name].get("_items") or []
                break
        status = minimal["status"] if minimal["status"] != "OK" else ("WARNING" if failed else "OK")
        detail = (f"{minimal.get('items', 0)} items on the first page ({minimal.get('folders', 0)} folders)"
                  + (", more pages" if minimal.get("more_pages") else "") if minimal["status"] == "OK" else "")
        steps.append({**_step("children", status, detail), "ms": sum(v.get("ms") or 0 for v in variants),
                      "request": minimal.get("request"), "error": minimal.get("error"),
                      "variants": [{k: v for k, v in x.items() if k != "_items"} for x in variants]})
    else:
        steps.append(_step("children", "SKIPPED", "no folder to list"))

    # 5 - one child folder (minimal request)
    sub_items: list[dict] = []
    sub = sorted((c for c in children if c.get("mimeType") == GOOGLE_FOLDER_MIME), key=lambda c: c.get("name", ""))
    if root is None or not sub:
        steps.append(_step("subfolder", "SKIPPED", "no child folder on the first page" if root is not None else ""))
    else:
        child = sub[0]
        kw = con.list_params(root, child["id"], Strategy("minimal", "user", _MINIMAL_FIELDS), page_size=100)
        resp, info = probe.call("subfolder", "minimal", lambda: files().list(**kw), "files.list", kw,
                                ids=[child["id"]], strategy="minimal")
        if resp is not None:
            sub_items = resp.get("files", [])
        steps.append(_step("subfolder", info["status"],
                           f"'{child.get('name', '')}': {len(sub_items)} items on the first page"
                           if resp is not None else f"'{child.get('name', '')}'", info))

    # 6 - one small supported data file: first bytes only, in memory, discarded
    candidates = [c for c in children + sub_items
                  if c.get("mimeType") not in (GOOGLE_FOLDER_MIME, GOOGLE_SHORTCUT_MIME)
                  and not is_media(c.get("mimeType")) and _supported(c.get("name", ""), c.get("mimeType", ""))]
    if not candidates:
        steps.append(_step("read_file", "SKIPPED", "no supported data file on the first page of the folder or "
                                                   "of its first child folder" if root is not None else ""))
    else:
        sized = [c for c in candidates if c.get("size") and c.get("mimeType") != GOOGLE_SHEET_MIME]
        binary = sorted((c for c in sized if int(c["size"]) <= max_file), key=lambda c: int(c["size"]))
        pick = binary[0] if binary else next((c for c in candidates if c.get("mimeType") != GOOGLE_SHEET_MIME), None)
        if pick is not None:
            kw = dict(fileId=pick["id"], supportsAllDrives=True)
            hdr = {"Range": f"bytes=0-{read_bytes - 1}"}
            data, info = probe.call("read_file", "range", lambda: files().get_media(**kw), "files.get_media", kw,
                                    ids=[pick["id"]], headers=hdr)
        else:
            pick = candidates[0]  # only Google Sheets: the export the import uses
            kw = dict(fileId=pick["id"], mimeType=config.system()["google_drive"]["google_sheet_export_mime"])
            data, info = probe.call("read_file", "export", lambda: files().export_media(**kw),
                                    "files.export_media", kw, ids=[pick["id"]])
        n = len(data) if isinstance(data, (bytes, bytearray)) else 0
        del data  # nothing is kept
        steps.append(_step("read_file", info["status"],
                           f"'{pick.get('name', '')}': {n} bytes read in memory and discarded"
                           if info["status"] == "OK" else f"'{pick.get('name', '')}'", info))

    # conclusion
    by_key = {s["key"]: s for s in steps}
    vby = {v["variant"]: v for v in variants}

    def failed(k: str) -> bool:
        return by_key.get(k, {}).get("status") == "FAILED"
    if by_key["token"]["status"] == "FAILED":
        code = "TOKEN_INVALID"
    elif failed("about"):
        code = "API_UNREACHABLE"
    elif failed("folder"):
        code = "FOLDER_UNREADABLE"
    elif vby.get("minimal", {}).get("status") == "FAILED":
        code = ("LIST_BACKEND_ERROR" if (vby["minimal"].get("error") or {}).get("category") == "backend"
                else "LIST_FAILED")
    elif (vby.get("v42_request", {}).get("status") == "FAILED"
          and (vby["v42_request"].get("error") or {}).get("category") == "backend"):
        code = "REQUEST_SHAPE"
    elif any(v["status"] == "FAILED" for v in variants):
        code = "VARIANT_FAILED"
    elif failed("subfolder"):
        code = "SUBFOLDER_FAILED"
    elif failed("read_file"):
        code = "READ_FAILED"
    elif probe.hit_budget:
        code = "TIME_BUDGET"
    else:
        code = "ALL_OK"
    failed_step = next((s["key"] for s in steps if s["status"] == "FAILED"), None)
    seconds = round(time.monotonic() - t0, 1)
    log.info("drive test diag=%s result=%s failed_step=%s conclusion=%s seconds=%.1f", diag_id,
             "OK" if failed_step is None else "FAILED", failed_step or "-", code, seconds)
    return {"diagnostic_id": diag_id, "ok": failed_step is None, "failed_step": failed_step, "seconds": seconds,
            "conclusion": {"code": code, "message": _MESSAGES[code]}, "steps": steps}
