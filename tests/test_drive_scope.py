"""v4.1: scan scope (priority / other-acquisition / skipped folders) and Google Drive partial
success, end to end through the real GoogleDriveConnector over a fake Drive v3 service built from
the synthetic fixture (no network, no credentials, nothing written anywhere)."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

import pytest

from ngm3d.connectors.gdrive import GoogleDriveConnector
from ngm3d.discovery.scope import TIER_NEUTRAL, TIER_OTHER, TIER_PRIORITY, ScanScope, folder_tier, relevant_file
from ngm3d.engine import ProcessRequest, process
from ngm3d.models import GOOGLE_FOLDER_MIME, GOOGLE_SHEET_MIME, SourceFile
from tests.fixtures import synthetic as syn
from tests.test_gdrive_connector import FakeFiles, gerr

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIMES = {".xlsx": XLSX, ".csv": "text/csv", ".pdf": "application/pdf", ".tif": "image/tiff"}
ROOT_ID = "1FakeDriveRoot00000000000000000"
URL = f"https://drive.google.com/drive/folders/{ROOT_ID}"


class DriveTree:
    """Fake Drive v3 over {path: bytes}: folders from the path segments, every query parsed,
    Google-style JSON errors for denied folders / downloads."""

    def __init__(self, root_name: str, files: dict[str, bytes], deny_list=(), deny_download=(), rate_limit_once=()):
        self.calls, self.headers = [], []
        self.deny_list, self.deny_download = set(deny_list), set(deny_download)
        self.rate_limit_once = set(rate_limit_once)
        self.meta = {ROOT_ID: {"id": ROOT_ID, "name": root_name, "mimeType": GOOGLE_FOLDER_MIME}}
        self.path_of = {ROOT_ID: ""}
        self.children = defaultdict(list)
        self.content: dict[str, bytes] = {}
        ids = {"": ROOT_ID}
        for n, (path, data) in enumerate(sorted(files.items())):
            parts = path.split("/")
            for i, part in enumerate(parts[:-1]):
                cur, parent = "/".join(parts[:i + 1]), "/".join(parts[:i])
                if cur not in ids:
                    ids[cur] = f"1Dir{len(ids):027d}"
                    m = {"id": ids[cur], "name": part, "mimeType": GOOGLE_FOLDER_MIME}
                    self.meta[ids[cur]], self.path_of[ids[cur]] = m, cur
                    self.children[ids[parent]].append(m)
            fid = f"1File{n:026d}"
            name = parts[-1]
            if name.endswith(".gsheet"):
                m = {"id": fid, "name": name[:-7], "mimeType": GOOGLE_SHEET_MIME, "version": "3"}
            else:
                ext = re.search(r"\.[^.]+$", name)
                m = {"id": fid, "name": name, "mimeType": MIMES.get(ext.group(0).lower() if ext else "", "text/plain"),
                     "size": str(len(data)), "md5Checksum": hashlib.md5(data).hexdigest()}
            self.meta[fid], self.path_of[fid], self.content[fid] = m, path, data
            self.children[ids["/".join(parts[:-1])]].append(m)

    def files(self):
        return FakeFiles(self)

    def respond(self, kind, kw):
        if kind == "get":
            if kw["fileId"] not in self.meta:
                raise gerr(404, "notFound", "File not found.")
            return self.meta[kw["fileId"]]
        if kind == "list":
            parents = re.findall(r"'([^']+)' in parents", kw["q"])
            for p in parents:
                path = self.path_of.get(p)
                if path in self.rate_limit_once:
                    self.rate_limit_once.discard(path)
                    raise gerr(403, "userRateLimitExceeded", "User rate limit exceeded.")
                if path in self.deny_list:
                    raise gerr(403, "insufficientFilePermissions",
                               "The user does not have sufficient permissions for this file.")
            return {"files": [{**m, "parents": [p]} for p in parents for m in self.children.get(p, [])]}
        if kind in ("get_media", "export_media"):
            fid = kw["fileId"]
            if self.path_of.get(fid) in self.deny_download:
                raise gerr(403, "cannotDownloadFile", "The user has not granted the app access to download.")
            return self.content[fid]
        raise AssertionError(kind)


@pytest.fixture
def drive(monkeypatch):
    """Patch the in-memory downloader so `fetch` runs through the fake requests."""
    import googleapiclient.http as gh

    class FakeDownload:
        def __init__(self, buf, request, chunksize):
            self.buf, self.request = buf, request

        def next_chunk(self, num_retries=0):
            self.buf.write(self.request.execute())
            return None, True

    monkeypatch.setattr(gh, "MediaIoBaseDownload", FakeDownload)

    def make(root_name, files, **kw):
        svc = DriveTree(root_name, files, **kw)
        return svc, GoogleDriveConnector(svc, user_email="viewer@example.org", sleep=lambda s: None)
    return make


# ----------------------------------------------------------------------------- scope rules
@pytest.mark.parametrize("name,parent,tier", [
    ("1. Geological Data Acquisition", None, TIER_NEUTRAL),   # the linked folder is never 'other'
    ("9. Drilling", None, TIER_PRIORITY),
    ("9. Drilling", TIER_NEUTRAL, TIER_PRIORITY),
    ("6. Drone", TIER_NEUTRAL, TIER_PRIORITY),
    ("0. Raw_Data", TIER_NEUTRAL, TIER_PRIORITY),
    ("UAV 2026", TIER_NEUTRAL, TIER_PRIORITY),
    ("3. Geochemistry", TIER_NEUTRAL, TIER_OTHER),
    ("5. Geophysics", TIER_NEUTRAL, TIER_OTHER),
    ("Reports", TIER_PRIORITY, TIER_OTHER),                   # 'other' wins over the priority parent
    ("XYDH2611", TIER_PRIORITY, TIER_PRIORITY),               # a hole folder inside drilling
    ("Magnetics", TIER_OTHER, TIER_OTHER),
    ("2026", TIER_NEUTRAL, TIER_NEUTRAL),
])
def test_folder_tiers(name, parent, tier):
    assert folder_tier(name, parent) == tier


def test_relevant_files_and_skipped_folders():
    sf = lambda path, name: SourceFile("x", name, path, "text/csv")  # noqa: E731
    assert not relevant_file(sf("5. Geophysics/Magnetics", "TMI.tif"))
    assert relevant_file(sf("5. Geophysics/Magnetics", "lidar_dtm.tif"))
    assert relevant_file(sf("3. Geochemistry/Collars", "check.csv"))
    assert relevant_file(sf("9. Drilling/Reports/2026", "XY_table.xlsx"))  # any folder below the link
    scope = ScanScope()
    assert not scope.descend("Project/11. Budget") and not scope.descend("Administration")
    assert not scope.descend("x/Sales 2026") and scope.descend("9. Drilling")
    assert scope.keep(sf("9. Drilling", "a.csv"), TIER_PRIORITY)
    assert not scope.keep(sf("3. Geochemistry", "soil_samples.csv"), TIER_OTHER)
    assert not scope.keep(sf("9. Drilling", "core.jpg"), TIER_PRIORITY)  # photos never kept


GDA = {  # a geological data acquisition folder (synthetic names)
    "0. Raw_Data/GPS/points.csv": b"a,b\n1,2\n",
    "3. Geochemistry/soil_samples.csv": b"a,b\n1,2\n",
    "3. Geochemistry/collar_check.csv": b"x,y\n3,4\n",
    "6. Drone/UAV 2026/survey_dsm.tif": b"II*\x00dsm",
    "9. Drilling/collars.csv": b"c,d\n5,6\n",
    "9. Drilling/XYDH2611/pxrf.csv": b"e,f\n7,8\n",
    "11. Budget/costs.csv": b"g,h\n9,0\n",
    "Administration/staff.csv": b"i,j\n1,1\n",
    "Notes/readme.txt": b"plain notes",
}


def _listing(make, root_name, files):
    from ngm3d.terrain.classify import descend_folder, keep_file

    svc, con = make(root_name, files)
    stats = {}
    out = con.list_tree(con.resolve(URL), keep_file, descend_folder, stats, scope=ScanScope())
    return svc, sorted(f.full_path for f in out), stats


def test_gda_folder_scope_priority_first_admin_never_entered(drive):
    svc, kept, stats = _listing(drive, "1. Geological Data Acquisition", GDA)
    assert kept == ["0. Raw_Data/GPS/points.csv", "3. Geochemistry/collar_check.csv", "6. Drone/UAV 2026/survey_dsm.tif",
                    "9. Drilling/XYDH2611/pxrf.csv", "9. Drilling/collars.csv", "Notes/readme.txt"]
    assert stats["not_relevant"] == 1 and stats["other_skipped"] == ["3. Geochemistry/soil_samples.csv"]
    assert stats["skipped_folders"] == 2  # budget + administration: never listed
    lists = [kw["q"] for k, kw in svc.calls if k == "list"]
    names = {v: svc.meta[v]["name"] for v in svc.meta}
    order = [[names[i] for i in re.findall(r"'([^']+)' in parents", q)] for q in lists]
    assert all(len(o) == 1 for o in order)  # v4.3: one folder per request
    flat = [n for o in order for n in o]
    assert flat[1:4] == ["0. Raw_Data", "6. Drone", "9. Drilling"]  # priority folders listed first
    assert "Notes" in flat
    assert "11. Budget" not in flat and "Administration" not in flat
    assert flat.index("3. Geochemistry") > flat.index("9. Drilling")
    assert stats["folders_by_tier"][TIER_PRIORITY] >= 4 and stats["folders_by_tier"][TIER_OTHER] == 1


def test_master_project_link_reaches_the_same_data(drive):
    master = {f"1. Exploration Stage/1. Geological Data Acquisition/{k}": v for k, v in GDA.items()}
    master["2. Finance/invoice.csv"] = b"k,l\n1,2\n"
    _, kept, stats = _listing(drive, "Project 2026", master)
    prefix = "1. Exploration Stage/1. Geological Data Acquisition/"
    _, gda_kept, _ = _listing(drive, "1. Geological Data Acquisition", GDA)
    assert kept == [prefix + k for k in gda_kept]
    assert stats["skipped_folders"] == 3


# ----------------------------------------------------------------------------- partial success, end to end
DENIED_PXRF = "1. Alpha North/FXDH2603/10. pXRF"
RESTRICTED = next(p for p in syn.alpha_files() if p.endswith("/FXDH2605_extra_readings.csv"))


def test_inaccessible_subfolder_and_file_give_partial_success(drive):
    files = syn.alpha_files()
    assert any(p.startswith(DENIED_PXRF + "/") for p in files) and RESTRICTED in files
    svc, con = drive(syn.ALPHA_NAME, files, deny_list={DENIED_PXRF}, deny_download={RESTRICTED},
                     rate_limit_once={"1. Alpha North"})
    res = process(con, ProcessRequest(source_url=URL))
    assert res.status == "MODEL_READY" and res.summary["run_status"] == "PARTIAL_SUCCESS"
    assert "Partial success: 2 Google Drive item(s)" in res.message
    issues = {i["path"]: i for i in res.discovery["access_issues"]}
    folder, file = issues[DENIED_PXRF], issues[RESTRICTED]
    assert (folder["kind"], folder["operation"], folder["http_status"], folder["reason"], folder["category"],
            folder["final_status"], folder["essential"]) == (
        "folder", "list_folder", 403, "insufficientFilePermissions", "permission", "SKIPPED", True)
    assert folder["link"].startswith("https://drive.google.com/drive/folders/1Dir") and folder["resolution"]
    assert (file["code"], file["operation"], file["category"], file["essential"]) == (
        "DOWNLOAD_RESTRICTED", "download", "download", True)
    # the rate-limited folder was retried, not reported; nothing was labelled 'access denied' wrongly
    assert "1. Alpha North" not in issues and res.summary["drive_rate_limited"] >= 1
    assert res.summary["access_issues"] == 2 and res.summary["access_issues_by_category"] == {
        "permission": 1, "download": 1}
    step = next(s for s in res.discovery["steps"] if s["key"] == "access")
    assert step["state"] == "warning" and step["count"] == 2
    # every hole is still in the audit: the one whose pXRF folder was unreadable included
    holes = {h["Hole_ID"] for h in res.audit}
    assert {"FXDH2601", "FXDH2603", "FXDH2605"} <= holes
    assert res.summary["holes_absolute_3d"] >= 3
    assert "access_issues" not in res.discovery["listing"] and "file_tiers" not in res.discovery["listing"]


def test_all_readable_without_terrain_is_a_stated_partial_success(drive):
    """Every file readable, but the folder has no DEM / orthophoto: v5.2 never calls a model without its terrain a
    complete success - it is PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE with the reason."""
    _, con = drive(syn.ALPHA_NAME, syn.alpha_files())
    res = process(con, ProcessRequest(source_url=URL))
    assert res.status == "MODEL_READY" and res.summary["run_status"] == "PARTIAL_SUCCESS"
    assert res.summary["run_label"] == "PARTIAL_SUCCESS — DRILLHOLES_READY, TERRAIN_UNAVAILABLE"
    assert "no DEM/DTM/DSM or orthophoto raster was found" in res.summary["statuses"]["unified"]["reason"]
    assert res.discovery["access_issues"] == [] and res.discovery["run_status"] == "PARTIAL_SUCCESS"
    assert "Partial success:" not in res.message  # no access / table / time problem to report
    stg = {x["key"]: x for x in res.run_stages["stages"]}
    assert stg["dem"]["state"] == "SKIPPED" and stg["dem"]["reason"].startswith("NOT_FOUND")
    assert stg["pxrf"]["state"] == "COMPLETED" and stg["validation"]["state"] == "PARTIAL"
    assert res.summary["listing_mode"] == "user"  # My Drive root: default corpus


def test_root_refusal_fails_with_diagnostics(drive):
    _, con = drive(syn.ALPHA_NAME, syn.alpha_files(), deny_list={""})
    res = process(con, ProcessRequest(source_url=URL))
    assert res.status == "FAILED" and res.error_code == "ACCESS_DENIED"
    assert res.discovery["run_status"] == "FAILED"
    (issue,) = res.discovery["access_issues"]
    assert issue["final_status"] == "FAILED" and issue["http_status"] == 403
    assert issue["reason"] == "insufficientFilePermissions" and issue["operation"] == "list_folder"
    assert "viewer@example.org" in res.message  # names the signed-in account, never a token


def test_server_returns_failure_diagnostics(drive):
    import json
    import threading
    import urllib.error
    import urllib.request

    from ngm3d.dashboard.server import make_server

    _, con = drive(syn.ALPHA_NAME, syn.alpha_files(), deny_list={""})
    srv = make_server("127.0.0.1", 0, {"NGM_AUTH_MODE": "demo"}, connector_factory=lambda s: con)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        req = urllib.request.Request(base + "/api/process", data=json.dumps({"source_url": URL}).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-NGM-Request": "1"})
        try:
            urllib.request.urlopen(req, timeout=60)
            raise AssertionError("expected an HTTP error")
        except urllib.error.HTTPError as exc:
            code, body = exc.code, json.loads(exc.read())
        assert code == 403 and body["error_code"] == "ACCESS_DENIED"
        diag = body["discovery_steps"]
        assert diag["run_status"] == "FAILED" and diag["access_issues"][0]["reason"] == "insufficientFilePermissions"
    finally:
        srv.shutdown()
        srv.server_close()
