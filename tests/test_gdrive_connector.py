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


class HttpErr(Exception):
    def __init__(self, status, content=b""):
        super().__init__(f"HTTP {status}")
        self.resp = type("R", (), {"status": status})()
        self.content = content


class Req:
    def __init__(self, svc, kind, kwargs):
        self.svc, self.kind, self.kwargs = svc, kind, kwargs

    def execute(self, num_retries=0):
        self.svc.calls.append((self.kind, self.kwargs))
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
    def __init__(self, shared_drive=None, fail_first=0, missing=False, denied=False):
        self.calls = []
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

    def respond(self, kind, kw):
        if self.fail_first > 0:
            self.fail_first -= 1
            raise HttpErr(503)
        if self.missing:
            raise HttpErr(404)
        if self.denied:
            raise HttpErr(403)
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


def connector(svc):
    return GoogleDriveConnector(svc, "svc@example.iam.gserviceaccount.com", retries=3, sleep=lambda s: None)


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
    svc = FakeService(shared_drive="0SharedDrive")
    con = connector(svc)
    con.list_files(con.resolve(URL))
    lists = [kw for k, kw in svc.calls if k == "list"]
    assert lists and all(kw["corpora"] == "drive" and kw["driveId"] == "0SharedDrive" for kw in lists)
    assert all(kw["includeItemsFromAllDrives"] for kw in lists)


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
    assert e.value.code == "ACCESS_DENIED"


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
