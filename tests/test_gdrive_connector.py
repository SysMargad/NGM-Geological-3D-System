"""Google Drive connector against a fake Drive v3 service (no network, no credentials)."""

from __future__ import annotations

import pytest

from ngm3d.connectors.base import SourceAccessError
from ngm3d.connectors.gdrive import GoogleDriveConnector
from ngm3d.models import GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, GOOGLE_SHORTCUT_MIME

ROOT = "1RootFolderAAAAAAAAAAAAAAAAAAAA"
SUB = "1SubFolderBBBBBBBBBBBBBBBBBBBBB"
LINKED = "1LinkedFolderCCCCCCCCCCCCCCCCC"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class Resp(dict):
    """httplib2-style response: status attribute + lower-case header dict."""

    def __init__(self, status, headers=None):
        super().__init__(headers or {})
        self.status = status


class HttpErr(Exception):
    def __init__(self, status, content=b"", headers=None):
        super().__init__(f"HTTP {status}")
        self.resp = Resp(status, headers)
        self.content = content


def gerr(status, reason, message="", headers=None):
    """An HttpError as Google sends it: JSON body with errors[].reason."""
    import json

    body = {"error": {"code": status, "message": message or reason,
                      "errors": [{"domain": "usageLimits", "reason": reason, "message": message or reason}]}}
    return HttpErr(status, json.dumps(body).encode(), headers)


class Req:
    def __init__(self, svc, kind, kwargs):
        self.svc, self.kind, self.kwargs = svc, kind, kwargs
        self.headers = {}

    def execute(self, num_retries=0):
        self.svc.calls.append((self.kind, self.kwargs))
        self.svc.headers.append((self.kind, dict(self.headers)))
        return self.svc.respond(self.kind, self.kwargs)


class FakeFiles:
    def __init__(self, svc):
        self.svc = svc

    def get(self, **kw):
        return Req(self.svc, "get", kw)

    def list(self, **kw):
        return Req(self.svc, "list", kw)

    def export_media(self, **kw):
        return Req(self.svc, "export_media", kw)

    def get_media(self, **kw):
        return Req(self.svc, "get_media", kw)


class FakeService:
    def __init__(self, shared_drive=None, fail_first=0, missing=False, denied=False, rules=()):
        self.calls = []
        self.headers = []
        # scripted errors: [match(kind, kwargs) -> bool, exception factory, times]
        self.rules = [list(r) for r in rules]
        self.shared_drive = shared_drive
        self.fail_first = fail_first
        self.missing = missing
        self.denied = denied
        self.meta = {
            ROOT: {"id": ROOT, "name": "Project 2026", "mimeType": GOOGLE_FOLDER_MIME, "driveId": shared_drive},
            "f-collar": {"id": "f-collar", "name": "collar.xlsx", "mimeType": XLSX, "size": "10", "md5Checksum": "abc",
                         "modifiedTime": "2026-01-01T00:00:00Z"},
            "f-target": {"id": "f-target", "name": "target.csv", "mimeType": "text/csv", "size": "4",
                         "md5Checksum": "def"},
        }
        self.children = {
            ROOT: [[self.meta["f-collar"], {"id": SUB, "name": "DH01", "mimeType": GOOGLE_FOLDER_MIME}],
                   [{"id": "s-folder", "name": "Linked", "mimeType": GOOGLE_SHORTCUT_MIME,
                     "shortcutDetails": {"targetId": LINKED, "targetMimeType": GOOGLE_FOLDER_MIME}},
                    {"id": "s-file", "name": "shortcut.csv", "mimeType": GOOGLE_SHORTCUT_MIME,
                     "shortcutDetails": {"targetId": "f-target", "targetMimeType": "text/csv"}}]],
            SUB: [[{"id": "f-sheet", "name": "pXRF", "mimeType": GOOGLE_SHEET_MIME, "version": "7"}]],
            LINKED: [[{"id": "f-linked", "name": "survey.csv", "mimeType": "text/csv", "size": "3",
                       "md5Checksum": "ghi"}]],
        }

    def files(self):
        return FakeFiles(self)

    def scripted(self, kind, kw):
        for rule in self.rules:
            if rule[2] > 0 and rule[0](kind, kw):
                rule[2] -= 1
                raise rule[1]()

    def respond(self, kind, kw):
        self.scripted(kind, kw)
        if self.fail_first > 0:
            self.fail_first -= 1
            raise HttpErr(503)
        if self.missing:
            raise HttpErr(404)
        if self.denied:
            raise gerr(403, "insufficientFilePermissions", "The user does not have sufficient permissions for this file.")
        if kind == "get":
            if kw["fileId"] not in self.meta:
                raise HttpErr(404)
            return self.meta[kw["fileId"]]
        if kind == "list":
            folder = kw["q"].split("'")[1]
            pages = self.children.get(folder, [[]])
            idx = int(kw.get("pageToken") or 0)
            out = {"files": pages[idx]}
            if idx + 1 < len(pages):
                out["nextPageToken"] = str(idx + 1)
            return out
        raise AssertionError(kind)


URL = f"https://drive.google.com/drive/folders/{ROOT}"


def connector(svc, sleeps=None):
    record = sleeps.append if sleeps is not None else (lambda s: None)
    return GoogleDriveConnector(svc, "svc@example.iam.gserviceaccount.com", retries=3, sleep=record)


def lists_for(folder):
    return lambda kind, kw: kind == "list" and f"'{folder}' in parents" in kw["q"]


def test_recursive_listing_with_pagination_and_shortcuts():
    svc = FakeService()
    con = connector(svc)
    root = con.resolve(URL)
    files = con.list_files(root)
    paths = {f.full_path for f in files}
    assert paths == {"collar.xlsx", "target.csv", "DH01/pXRF", "Linked/survey.csv"}
    sheet = next(f for f in files if f.name == "pXRF")
    assert sheet.extension == ".gsheet" and sheet.checksum == "v7"
    assert all(k in ("get", "list") for k, _ in svc.calls)  # read-only API calls only
    assert all(kw.get("supportsAllDrives") for k, kw in svc.calls)


def test_shared_drive_corpora():
    """v4.3: a folder in a shared drive is listed with the simple request first - corpora=user
    (everything the account can open, from every drive), spaces=drive - never allDrives by
    default (v4.1/v4.2 started with allDrives)."""
    svc = FakeService(shared_drive="0SharedDrive")
    con = connector(svc)
    con.list_files(con.resolve(URL))
    lists = [kw for k, kw in svc.calls if k == "list"]
    assert lists and all(kw["corpora"] == "user" and kw["spaces"] == "drive" and "driveId" not in kw for kw in lists)
    assert all(kw["includeItemsFromAllDrives"] and kw["supportsAllDrives"] for kw in lists)
    assert con.mode_fallbacks == []


def test_transient_errors_retried():
    svc = FakeService(fail_first=2)
    assert connector(svc).resolve(URL).name == "Project 2026"


def test_not_found_message_names_service_account():
    with pytest.raises(SourceAccessError) as e:
        connector(FakeService(missing=True)).resolve(URL)
    assert e.value.code == "NOT_FOUND" and "svc@example.iam.gserviceaccount.com" in e.value.message


def test_access_denied():
    with pytest.raises(SourceAccessError) as e:
        connector(FakeService(denied=True)).resolve(URL)
    d = e.value.detail
    assert e.value.code == "ACCESS_DENIED" and d["reason"] == "insufficientFilePermissions"
    assert d["http_status"] == 403 and d["operation"] == "resolve" and d["final_status"] == "FAILED"
    assert d["link"] == URL and d["retries"] == 0 and d["category"] == "permission"


def test_unknown_403_is_not_reported_as_access_denied():
    class Odd(FakeService):
        def respond(self, kind, kw):
            raise HttpErr(403, b'{"error": {"errors": [{"reason": "somethingNew"}], "message": "odd"}}')

    with pytest.raises(SourceAccessError) as e:
        connector(Odd()).resolve(URL)
    assert e.value.code == "DRIVE_ERROR" and e.value.detail["reason"] == "somethingNew"
    assert "HTTP 403, somethingNew" in e.value.message and "refused access" not in e.value.message


def test_drive_api_not_enabled_is_explained():
    class Disabled(FakeService):
        def respond(self, kind, kw):
            raise HttpErr(403, b'{"error": {"errors": [{"reason": "accessNotConfigured"}], "status": "PERMISSION_DENIED"}}')

    with pytest.raises(SourceAccessError) as e:
        connector(Disabled()).resolve(URL)
    assert e.value.code == "DRIVE_API_DISABLED" and "Google Drive API" in e.value.message


def test_invalid_url_rejected_before_any_request():
    svc = FakeService()
    with pytest.raises(SourceAccessError) as e:
        connector(svc).resolve("https://example.com/x")
    assert e.value.code == "INVALID_URL" and svc.calls == []


def test_folder_link_to_file_rejected():
    svc = FakeService()
    svc.meta["1AFileNotAFolder000"] = {"id": "1AFileNotAFolder000", "name": "x.xlsx", "mimeType": XLSX}
    with pytest.raises(SourceAccessError) as e:
        connector(svc).resolve("https://drive.google.com/drive/folders/1AFileNotAFolder000")
    assert e.value.code == "NOT_A_FOLDER"


def test_unknown_id_not_found_without_retries():
    svc = FakeService()
    with pytest.raises(SourceAccessError) as e:
        connector(svc).resolve("https://drive.google.com/drive/folders/1DoesNotExist0000000")
    assert e.value.code == "NOT_FOUND" and len(svc.calls) == 1  # a 404 is not retried


def test_download_in_memory_and_sheet_export(monkeypatch):
    import googleapiclient.http as gh

    class FakeDownload:
        def __init__(self, buf, request, chunksize):
            self.buf, self.request = buf, request

        def next_chunk(self, num_retries=0):
            self.request.svc.calls.append((self.request.kind, self.request.kwargs))
            self.buf.write(b"DATA")
            return None, True

    monkeypatch.setattr(gh, "MediaIoBaseDownload", FakeDownload)
    svc = FakeService()
    con = connector(svc)
    files = con.list_files(con.resolve(URL))
    sheet = next(f for f in files if f.name == "pXRF")
    assert con.fetch(sheet) == b"DATA"
    kind, kw = svc.calls[-1]
    assert kind == "export_media" and kw["mimeType"] == XLSX
    csv = next(f for f in files if f.name == "target.csv")
    assert con.fetch(csv) == b"DATA" and svc.calls[-1][0] == "get_media"


# ----------------------------------------------------------------------------- master-project tree listing
class TreeService(FakeService):
    """Answers batched "('a' in parents or 'b' in parents) and ..." queries, two items per page."""

    def __init__(self, rules=()):
        super().__init__(rules=rules)
        F = GOOGLE_FOLDER_MIME

        def f(i, name, mime="text/csv", size="5"):
            return {"id": i, "name": name, "mimeType": mime, "size": size, "md5Checksum": i}

        def sc(i, name, target, tmime):
            return {"id": i, "name": name, "mimeType": GOOGLE_SHORTCUT_MIME,
                    "shortcutDetails": {"targetId": target, "targetMimeType": tmime}}

        self.meta["f-outside"] = f("f-outside", "dem.tif", "image/tiff", "900")
        self.tree = {
            ROOT: [{"id": "A", "name": "1. Exploration", "mimeType": F}, {"id": "D", "name": "2. Drilling", "mimeType": F},
                   {"id": "B", "name": "6. Budget", "mimeType": F}, sc("s1", "Exploration link", "A", F),
                   sc("s2", "collar link", "fa", "text/csv"), sc("s3", "DEM link", "f-outside", "image/tiff"),
                   f("fn", "notes.pdf", "application/pdf")],
            "A": [f("fa", "collar.csv"), {"id": "C", "name": "XYDH2611", "mimeType": F}, sc("s4", "up", ROOT, F)],
            "B": [f("fb", "budget.csv")],
            "C": [f("fc", "pxrf.csv")],
            "D": [f("fd", "survey.csv")],
        }

    def respond(self, kind, kw):
        if kind != "list":
            return super().respond(kind, kw)
        self.scripted(kind, kw)
        import re

        parents = re.findall(r"'([^']+)' in parents", kw["q"])
        items = [{**m, "parents": [p]} for p in parents for m in self.tree.get(p, [])]
        idx = int(kw.get("pageToken") or 0)
        out = {"files": items[idx:idx + 2]}
        if idx + 2 < len(items):
            out["nextPageToken"] = str(idx + 2)
        return out


def test_tree_listing_one_folder_per_request_skips_admin_and_resolves_shortcuts():
    import re

    from ngm3d.terrain.classify import descend_folder, keep_file

    svc = TreeService()
    svc.tree["A"].append({"id": "ph", "name": "IMG_0001.JPG", "mimeType": "image/jpeg", "size": "9"})
    con = connector(svc)
    stats, seen = {}, []
    files = con.list_tree(con.resolve(URL), keep_file, descend_folder, stats, lambda folders, kept: seen.append(kept))
    names = sorted(f.full_path for f in files)
    assert names == ["1. Exploration/XYDH2611/pxrf.csv", "1. Exploration/collar.csv", "2. Drilling/survey.csv",
                     "dem.tif"]  # file shortcut resolved once, folder shortcut loop and duplicate not re-listed
    lists = [kw for kind, kw in svc.calls if kind == "list"]
    # v4.3: one folder per request (no OR-combined parents), no media clauses, no sorting
    assert all(len(re.findall(r"' in parents", kw["q"])) == 1 for kw in lists)
    assert all("mimeType" not in kw["q"] and "orderBy" not in kw for kw in lists)
    assert all(kw["pageSize"] == 100 and kw["corpora"] == "user" for kw in lists)
    assert any(kw.get("pageToken") for kw in lists)  # paginated
    assert not any("'B' in parents" in kw["q"] for kw in lists)  # budget folder never entered
    assert stats["media_skipped"] == 1 and "1. Exploration/IMG_0001.JPG" not in stats["paths"]  # photo dropped here
    assert stats["skipped_folders"] == 1 and stats["shortcuts"] == 4 and stats["kept"] == 4
    assert "notes.pdf" in stats["paths"] and "1. Exploration/XYDH2611" in stats["paths"] and seen[-1] == 4
    gets = [kw["fileId"] for kind, kw in svc.calls if kind == "get"]
    # shortcuts are resolved after the real tree: the target listed at its own place is not fetched again,
    # the folder shortcut back to the root and the one to an already-listed folder are never fetched
    assert gets.count("f-outside") == 1 and "fa" not in gets and "A" not in gets
    assert stats["access_issues"] == [] and stats["duplicates"] == 0


def test_tree_listing_limits_kept_files():
    from ngm3d.terrain.classify import descend_folder, keep_file

    con = connector(TreeService())
    con.max_files = 2
    with pytest.raises(SourceAccessError) as exc:
        con.list_tree(con.resolve(URL), keep_file, descend_folder)
    assert exc.value.code == "TOO_MANY_FILES"


# ----------------------------------------------------------------------------- v4.1: errors, retries, modes
@pytest.mark.parametrize("status,reason,category,code,retryable", [
    (403, "userRateLimitExceeded", "rate_limit", "RATE_LIMITED", True),
    (403, "rateLimitExceeded", "rate_limit", "RATE_LIMITED", True),
    (403, "dailyLimitExceeded", "rate_limit", "QUOTA_EXCEEDED", False),
    (403, "insufficientFilePermissions", "permission", "ACCESS_DENIED", False),
    (403, "forbidden", "permission", "ACCESS_DENIED", False),
    (403, "insufficientPermissions", "oauth", "OAUTH_SCOPE", False),
    (403, "teamDriveMembershipRequired", "shared_drive", "SHARED_DRIVE_ACCESS", False),
    (403, "cannotDownloadFile", "download", "DOWNLOAD_RESTRICTED", False),
    (403, "domainPolicy", "oauth", "DOMAIN_POLICY", False),
    (403, "somethingNew", "other", "DRIVE_ERROR", False),
    (401, "authError", "oauth", "AUTH_EXPIRED", False),
    (404, "notFound", "not_found", "NOT_FOUND", False),
    (500, "backendError", "backend", "DRIVE_ERROR", True),
    (503, "", "backend", "DRIVE_ERROR", True),
    (429, "", "rate_limit", "RATE_LIMITED", True),
])
def test_error_classification_uses_status_and_reason(status, reason, category, code, retryable):
    from ngm3d.connectors.drive_errors import classify

    err = classify(gerr(status, reason) if reason else HttpErr(status))
    assert (err.http_status, err.category, err.code, err.retryable) == (status, category, code, retryable)
    if reason:
        assert err.reason == reason


def test_error_classification_reads_error_info_and_retry_after():
    from ngm3d.connectors.drive_errors import classify

    body = (b'{"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "scope",'
            b' "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",'
            b' "reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}')
    assert classify(HttpErr(403, body)).code == "OAUTH_SCOPE"
    assert classify(HttpErr(429, headers={"retry-after": "7"})).retry_after == 7.0
    assert classify(HttpErr(403)).code == "DRIVE_ERROR"  # a bare 403 is not "access denied"
    assert classify(ConnectionResetError("reset")).retryable  # transport error: retried


def test_rate_limit_403_is_retried_and_never_access_denied():
    sleeps = []
    svc = FakeService(rules=[(lambda k, kw: k == "get", lambda: gerr(403, "userRateLimitExceeded"), 2)])
    con = connector(svc, sleeps)
    assert con.resolve(URL).name == "Project 2026"
    assert con.counters["rate_limited"] == 2 and con.counters["retries"] == 2
    assert con.min_interval >= 0.25  # requests slowed down for the rest of the run


def test_rate_limit_after_retries_is_reported_as_rate_limit():
    svc = FakeService(rules=[(lambda k, kw: True, lambda: gerr(403, "rateLimitExceeded"), 99)])
    with pytest.raises(SourceAccessError) as e:
        connector(svc).resolve(URL)
    d = e.value.detail
    assert e.value.code == "RATE_LIMITED" and d["category"] == "rate_limit" and d["retries"] == 3
    assert "not a permission problem" in e.value.message and len(svc.calls) == 4


def test_429_honours_retry_after_and_backoff_is_bounded():
    sleeps = []
    svc = FakeService(rules=[(lambda k, kw: True, lambda: HttpErr(429, headers={"retry-after": "7"}), 1)])
    con = connector(svc, sleeps)
    assert con.resolve(URL).id == ROOT and max(sleeps) >= 7
    for attempt in range(12):
        ceiling = min(con.backoff_max, con.backoff_base * 2 ** attempt)
        assert ceiling / 2 <= con._backoff(attempt, None) <= ceiling <= con.backoff_max
    assert con._backoff(0, 999) == 120.0  # a huge Retry-After is capped


def test_run_retry_budget_stops_retrying():
    svc = FakeService(rules=[(lambda k, kw: True, lambda: gerr(500, "backendError"), 99)])
    con = connector(svc)
    con.run_retry_budget = 0
    with pytest.raises(SourceAccessError) as e:
        con.resolve(URL)
    assert e.value.code == "DRIVE_ERROR" and len(svc.calls) == 1


def test_incorrect_folder_id_reports_not_found_with_detail():
    bad = "1DoesNotExist0000000"
    with pytest.raises(SourceAccessError) as e:
        connector(FakeService()).resolve(f"https://drive.google.com/drive/folders/{bad}")
    d = e.value.detail
    assert (e.value.code, d["http_status"], d["operation"], d["final_status"]) == ("NOT_FOUND", 404, "resolve", "FAILED")
    assert d["link"] == f"https://drive.google.com/drive/folders/{bad}" and d["resolution"]


def test_viewer_listing_in_my_drive_uses_default_corpus():
    svc = FakeService()
    con = connector(svc)
    con.list_files(con.resolve(URL))
    lists = [kw for k, kw in svc.calls if k == "list"]
    assert lists and all(kw["corpora"] == "user" and "driveId" not in kw and kw["supportsAllDrives"] for kw in lists)


def test_shared_drive_mode_fallback_when_a_mode_is_refused():
    refuse = lambda k, kw: k == "list" and kw.get("corpora") == "user"  # noqa: E731
    svc = FakeService(shared_drive="0SharedDrive", rules=[(refuse, lambda: gerr(404, "notFound"), 99)])
    con = connector(svc)
    files = con.list_files(con.resolve(URL))
    assert {f.full_path for f in files} >= {"collar.xlsx", "DH01/pXRF"}
    fb = con.mode_fallbacks[0]
    assert fb["used"] == "drive" and fb["tried"][0]["mode"] == "user" and fb["tried"][0]["http_status"] == 404
    modes = [kw.get("corpora") for k, kw in svc.calls if k == "list"]
    assert modes.count("user") == 1  # the working strategy is kept for the rest of the run
    assert all(kw["driveId"] == "0SharedDrive" for k, kw in svc.calls if k == "list" and kw["corpora"] == "drive")


def test_shared_drive_strategy_order():
    """user -> drive (verified driveId) -> user_minimal -> allDrives (last)."""
    member_only = lambda k, kw: k == "list" and kw.get("corpora") != "drive"  # noqa: E731
    svc = FakeService(shared_drive="0SharedDrive",
                      rules=[(member_only, lambda: gerr(403, "insufficientFilePermissions"), 99)])
    con = connector(svc)
    con.list_files(con.resolve(URL))
    ok = [kw for k, kw in svc.calls if k == "list" and kw.get("corpora") == "drive"]
    assert ok and all(kw["driveId"] == "0SharedDrive" for kw in ok)

    svc = FakeService(shared_drive="0SharedDrive",
                      rules=[(lambda k, kw: k == "list", lambda: gerr(403, "teamDriveMembershipRequired"), 99)])
    con = connector(svc)
    with pytest.raises(SourceAccessError) as e:
        con.list_files(con.resolve(URL))
    assert e.value.code == "SHARED_DRIVE_ACCESS"
    assert [m["mode"] for m in e.value.detail["modes_tried"]] == ["user", "drive", "user_minimal", "allDrives"]


def test_resource_keys_are_sent_for_link_and_shortcut_targets():
    svc = FakeService()
    svc.children[ROOT][1][1]["shortcutDetails"]["targetResourceKey"] = "0-targetkey"
    con = connector(svc)
    con.list_files(con.resolve(URL + "?resourcekey=0-rootkey&usp=drive_link"))
    first_kind, first_headers = svc.headers[0]
    assert first_kind == "get" and first_headers["X-Goog-Drive-Resource-Keys"] == f"{ROOT}/0-rootkey"
    root_list = next(h for (k, h), (_, kw) in zip(svc.headers, svc.calls) if k == "list" and ROOT in kw["q"])
    assert root_list["X-Goog-Drive-Resource-Keys"] == f"{ROOT}/0-rootkey"
    target_get = next(h for (k, h), (_, kw) in zip(svc.headers, svc.calls)
                      if k == "get" and kw["fileId"] == "f-target")
    assert target_get["X-Goog-Drive-Resource-Keys"] == "f-target/0-targetkey"


# ----------------------------------------------------------------------------- v4.1: partial success in the tree
def tree(con, svc, **kw):
    from ngm3d.terrain.classify import descend_folder, keep_file

    stats = {}
    files = con.list_tree(con.resolve(URL), keep_file, descend_folder, stats, **kw)
    return sorted(f.full_path for f in files), stats


def test_inaccessible_subfolder_is_recorded_and_the_rest_is_read():
    svc = TreeService(rules=[(lists_for("A"), lambda: gerr(403, "insufficientFilePermissions", "no access"), 99)])
    con = connector(svc)
    names, stats = tree(con, svc)
    assert names == ["2. Drilling/survey.csv", "dem.tif"]  # the sibling folder D is still read
    folder = next(i for i in stats["access_issues"] if i["kind"] == "folder")
    assert folder["path"] == "1. Exploration" and folder["http_status"] == 403
    assert folder["reason"] == "insufficientFilePermissions" and folder["operation"] == "list_folder"
    assert folder["code"] == "ACCESS_DENIED" and folder["final_status"] == "SKIPPED" and folder["google_message"]
    assert "link" in folder and folder["essential"] is False  # (fake IDs are too short to form a link)
    assert [m["mode"] for m in folder["modes_tried"]] == ["user", "user_minimal", "allDrives"]
    # the file shortcut into the unreadable folder is reported, not silently dropped
    sc = next(i for i in stats["access_issues"] if i["kind"] == "shortcut")
    assert sc["category"] == "shortcut" and sc["operation"] == "resolve_shortcut"


def test_root_listing_failure_is_fatal_with_detail():
    svc = TreeService(rules=[(lists_for(ROOT), lambda: gerr(403, "insufficientFilePermissions"), 99)])
    with pytest.raises(SourceAccessError) as e:
        tree(connector(svc), svc)
    d = e.value.detail
    assert e.value.code == "ACCESS_DENIED" and d["final_status"] == "FAILED" and d["essential"]
    assert d["operation"] == "list_folder" and d["reason"] == "insufficientFilePermissions"


def test_expired_sign_in_stops_the_tree_listing():
    svc = TreeService(rules=[(lists_for("D"), lambda: gerr(401, "authError"), 99)])
    with pytest.raises(SourceAccessError) as e:
        tree(connector(svc), svc)
    assert e.value.code == "AUTH_EXPIRED"
    assert sum(1 for k, kw in svc.calls if k == "list" and "'D' in parents" in kw["q"]) == 1  # not retried


def test_rate_limited_folder_is_deferred_then_read():
    svc = TreeService(rules=[(lists_for("D"), lambda: gerr(403, "userRateLimitExceeded"), 4)])
    con = connector(svc)
    names, stats = tree(con, svc)
    assert "2. Drilling/survey.csv" in names and "1. Exploration/collar.csv" in names
    assert stats["access_issues"] == [] and stats["requests"]["rate_limited"] == 4


def test_persistent_rate_limit_is_reported_as_rate_limit_not_permission():
    svc = TreeService(rules=[(lists_for("D"), lambda: gerr(403, "userRateLimitExceeded"), 99)])
    con = connector(svc)
    con.run_retry_budget = 1e9
    names, stats = tree(con, svc)
    issues = [i for i in stats["access_issues"] if i["kind"] == "folder"]
    # the folder is retried once after the other folders, then reported; its sibling is read
    assert {i["path"] for i in issues} == {"2. Drilling"} and "dem.tif" in names
    assert "1. Exploration/collar.csv" in names
    assert all(i["code"] == "RATE_LIMITED" and i["category"] == "rate_limit" for i in issues)
    assert not any(i["code"] == "ACCESS_DENIED" for i in stats["access_issues"])


def test_broken_and_inaccessible_shortcuts_are_recorded():
    svc = TreeService(rules=[(lambda k, kw: k == "get" and kw["fileId"] == "f-locked",
                              lambda: gerr(403, "insufficientFilePermissions"), 99)])
    svc.tree[ROOT] += [{"id": "s5", "name": "dangling", "mimeType": GOOGLE_SHORTCUT_MIME, "shortcutDetails": {}},
                       {"id": "s6", "name": "locked.csv", "mimeType": GOOGLE_SHORTCUT_MIME,
                        "shortcutDetails": {"targetId": "f-locked", "targetMimeType": "text/csv"}}]
    names, stats = tree(connector(svc), svc)
    assert "2. Drilling/survey.csv" in names and "dem.tif" in names
    codes = sorted(i["code"] for i in stats["access_issues"])
    assert codes == ["ACCESS_DENIED", "SHORTCUT_BROKEN"]
    assert all(i["category"] == "shortcut" for i in stats["access_issues"])


def test_identical_copies_are_read_once():
    svc = TreeService()
    svc.tree["D"].append({"id": "fd2", "name": "collar_copy.csv", "mimeType": "text/csv", "size": "5",
                          "md5Checksum": "fa"})
    names, stats = tree(connector(svc), svc)
    assert stats["duplicates"] == 1 and "2. Drilling/collar_copy.csv" not in names
    assert stats["duplicate_paths"][0].startswith("2. Drilling/collar_copy.csv = ")
