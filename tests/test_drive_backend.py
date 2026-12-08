"""v4.3: persistent Google Drive HTTP 500 internalError - bounded retries, explicit listing
strategies, circuit breaker, request diagnostics and the connection test.

Production evidence (Render log, 2026-12-08): after sign-in, a Drive request failed with HTTP 500
internalError on every one of 6 retries, in repeated cycles. These tests reproduce that against a
fake Drive v3 service (no network, no credentials, synthetic names only)."""

from __future__ import annotations

import json
import logging

import pytest

from ngm3d.connectors.base import SourceAccessError
from ngm3d.connectors.drive_check import CONCLUSIONS, STEPS, VARIANTS, connection_test
from ngm3d.connectors.drive_errors import describe_request, request_id, sanitize_message
from ngm3d.connectors.gdrive import GoogleDriveConnector
from ngm3d.engine import ProcessRequest, process
from ngm3d.models import GOOGLE_FOLDER_MIME
from tests.test_gdrive_connector import (ROOT, URL, FakeService, HttpErr, Req, TreeService, connector, gerr,
                                         lists_for, tree)
from tests.test_server import (DEMO, OAUTH_ENV, Browser, FakeGoogle, _sign_in,  # noqa: F401  (fixtures)
                               start)

MINIMAL = "files(id,name,mimeType)"
STANDARD = lambda kw: "md5Checksum" in kw.get("fields", "")  # noqa: E731  (the import's field mask)


def internal_error(request_header=None):
    """Google's answer in the production log: HTTP 500, reason internalError."""
    return lambda: gerr(500, "internalError", f"Internal Error for {ROOT}",
                        headers={"x-goog-request-id": request_header} if request_header else None)


class BackendTree(TreeService):
    """TreeService that honours a minimal field mask (so metadata must be read per file) and
    answers files.get for every tree item."""

    def __init__(self, rules=(), extra_root_folders=()):
        super().__init__(rules=rules)
        for fid in extra_root_folders:
            self.tree[ROOT].append({"id": fid, "name": f"Area {fid}", "mimeType": GOOGLE_FOLDER_MIME})
            self.tree[fid] = [{"id": f"f{fid}", "name": f"collar_{fid}.csv", "mimeType": "text/csv", "size": "5",
                               "md5Checksum": f"m{fid}"}]
        for items in self.tree.values():
            for m in items:
                self.meta.setdefault(m["id"], m)

    def respond(self, kind, kw):
        out = super().respond(kind, kw)
        if kind == "list" and MINIMAL in kw.get("fields", ""):
            out = {**out, "files": [{k: m[k] for k in ("id", "name", "mimeType") if k in m} for m in out["files"]]}
        return out


def list_calls(svc, pred=lambda kw: True):
    return [kw for k, kw in svc.calls if k == "list" and pred(kw)]


BASELINE = ["1. Exploration/XYDH2611/pxrf.csv", "1. Exploration/collar.csv", "2. Drilling/survey.csv", "dem.tif"]


# ----------------------------------------------------------------------------- listing under server errors
def test_persistent_internal_error_falls_back_to_minimal_listing():
    """The import's request fails with 500 internalError every time: after its bounded retries
    the next strategy (minimal field mask + metadata per file) reads the same tree and becomes the
    run's default, so the failing request is not repeated for the other folders."""
    failing = lambda k, kw: k == "list" and STANDARD(kw) and kw["corpora"] == "user"  # noqa: E731
    svc = BackendTree(rules=[(failing, internal_error(), 999)])
    con = connector(svc)
    names, stats = tree(con, svc)
    assert names == BASELINE and stats["access_issues"] == []  # nothing lost, nothing reported as empty
    assert stats["listing_mode"] == "user_minimal" and stats["strategies_disabled"] == []
    std = list_calls(svc, lambda kw: STANDARD(kw) and kw["corpora"] == "user")
    assert len(std) == 3  # the root only: 1 + backend_retries attempts, then never again for this run
    rec = stats["failed_requests"][-1]
    assert (rec["method"], rec["http_status"], rec["reason"], rec["strategy"], rec["corpus"]) == (
        "files.list", 500, "internalError", "user", "user")
    assert rec["page_size"] == 100 and rec["q_parents"] == 1 and rec["attempt"] == 3 and rec["max_attempts"] == 3
    assert rec["fallback"] == "user_minimal" and rec["next"] == "give_up"
    assert rec["params"] == ["corpora", "fields", "includeItemsFromAllDrives", "pageSize", "q", "spaces",
                             "supportsAllDrives"]
    assert stats["requests"]["backend_errors"] == 3 and stats["requests"]["fallbacks"] == 1
    assert not stats["circuit_open"]


def test_folder_failing_on_every_strategy_is_reported_not_empty():
    svc = BackendTree(rules=[(lists_for("D"), internal_error(), 999)])
    con = connector(svc)
    names, stats = tree(con, svc)
    assert "2. Drilling/survey.csv" not in names and "1. Exploration/collar.csv" in names
    folder = next(i for i in stats["access_issues"] if i["kind"] == "folder")
    assert folder["path"] == "2. Drilling" and folder["final_status"] == "SKIPPED"
    assert folder["category"] == "backend" and folder["http_status"] == 500 and folder["reason"] == "internalError"
    assert [m["mode"] for m in folder["modes_tried"]] == ["user", "user_minimal", "allDrives"]
    assert folder["request"]["method"] == "files.list" and folder["request"]["strategy"] == "allDrives"
    assert "server error on Google's side" in folder["message"] and "not a permission problem" in folder["message"]
    assert stats["folders_not_listed"] == 1
    assert len(list_calls(svc, lambda kw: "'D' in parents" in kw["q"])) == 9  # 3 strategies x 3 attempts, bounded


def test_circuit_breaker_stops_identical_failing_requests():
    """Every subfolder listing fails with 500: after two folders every strategy is switched off and
    the remaining folders are reported as not listed - without sending another request."""
    not_root = lambda k, kw: k == "list" and f"'{ROOT}' in parents" not in kw["q"]  # noqa: E731
    svc = BackendTree(rules=[(not_root, internal_error(), 999)], extra_root_folders=("E", "F", "G"))
    con = connector(svc)
    names, stats = tree(con, svc)
    assert stats["circuit_open"] and set(stats["strategies_disabled"]) == {"user", "user_minimal", "allDrives"}
    for fid in ("E", "F", "G"):
        assert not list_calls(svc, lambda kw, fid=fid: f"'{fid}' in parents" in kw["q"])
    opened = [i for i in stats["access_issues"] if i["code"] == "DRIVE_BACKEND_UNAVAILABLE"]
    assert {i["path"] for i in opened} == {"Area E", "Area F", "Area G"}
    assert all(i["circuit_open"] and i["final_status"] == "SKIPPED" and i["resolution"] for i in opened)
    sub = list_calls(svc, lambda kw: f"'{ROOT}' in parents" not in kw["q"])
    assert len(sub) == 2 * 3 * 3  # two folders x three strategies x three attempts, then nothing
    assert stats["folders_not_listed"] == 5 and "dem.tif" in names  # the root's own files are still read


def test_root_internal_error_is_fatal_with_request_details():
    svc = BackendTree(rules=[(lists_for(ROOT), internal_error("req-abc_123"), 999)])
    con = connector(svc)
    with pytest.raises(SourceAccessError) as e:
        tree(con, svc)
    d = e.value.detail
    assert e.value.code == "DRIVE_ERROR" and d["final_status"] == "FAILED" and d["essential"]
    assert [(m["mode"], m["http_status"], m["reason"]) for m in d["modes_tried"]] == [
        ("user", 500, "internalError"), ("user_minimal", 500, "internalError"), ("allDrives", 500, "internalError")]
    r = d["request"]
    assert (r["method"], r["corpus"], r["request_id"], r["fallback"]) == ("files.list", "allDrives", "req-abc_123", None)
    assert ROOT not in r["message"] and "<id>" in r["message"]
    assert len(list_calls(svc)) == 9  # v4.2: 2 cycles x 7 attempts of the same request; now bounded and varied


def test_server_error_retries_are_bounded_rate_limits_longer():
    svc = FakeService(rules=[(lambda k, kw: k == "get", lambda: gerr(500, "internalError"), 999)])
    sleeps = []
    con = connector(svc, sleeps)
    with pytest.raises(SourceAccessError) as e:
        con.resolve(URL)
    assert len(svc.calls) == 1 + con.backend_retries == 3 and len(sleeps) <= 2 + 3  # backoff + pacing only
    assert e.value.detail["retries"] == 2 and e.value.detail["request"]["method"] == "files.get"
    svc = FakeService(rules=[(lambda k, kw: k == "get", lambda: gerr(403, "userRateLimitExceeded"), 3)])
    assert connector(svc).resolve(URL).id == ROOT  # 3 rate limits retried (retries=3), then answered


def test_failed_request_log_lines_carry_shape_not_identifiers(caplog):
    svc = BackendTree(rules=[(lists_for(ROOT), internal_error("trace-77"), 999)])
    con = connector(svc)
    con.diag_id = "abcd1234"
    with caplog.at_level(logging.INFO), pytest.raises(SourceAccessError):
        tree(con, svc)
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("ngm3d")]
    failed = [x for x in lines if x.startswith("drive request failed")]
    assert len(failed) == 9 and all("diag=abcd1234" in x for x in failed)
    first = failed[0]
    for part in ("method=files.list", "strategy=user", "corpus=user", "page_size=100", "http=500",
                 "reason=internalError", "attempt=1/3", "request_id=trace-77", "next=retry", "q_parents=1",
                 "params=corpora,fields,includeItemsFromAllDrives,pageSize,q,spaces,supportsAllDrives"):
        assert part in first, part
    assert any("drive listing fallback diag=abcd1234 from=user to=user_minimal" in x for x in lines)
    text = "\n".join(lines)
    assert "message=Internal Error for <id>" in first
    for leak in (ROOT, "Project 2026", "Exploration", "svc@example"):
        assert leak not in text, leak


def test_engine_run_with_persistent_internal_error_reports_the_failed_request(caplog):
    svc = BackendTree(rules=[(lists_for(ROOT), internal_error(), 999)])
    con = connector(svc)
    with caplog.at_level(logging.INFO):
        res = process(con, ProcessRequest(source_url=URL))
    assert res.status == "FAILED" and res.error_code == "DRIVE_ERROR"
    dg = res.diagnostic
    assert dg["category"] == "drive" and dg["drive_request"]["http_status"] == 500
    assert dg["drive_request"]["diag"] == dg["id"] and len(dg["drive_strategies_tried"]) == 3
    assert dg["drive_backend_errors"] == 9 and dg["drive_requests"] >= 10
    assert res.discovery["listing"]["failed_requests"] and res.discovery["access_issues"][0]["request"]
    run = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("run diag="))
    assert f"run diag={dg['id']}" in run and "drive_failed=files.list/allDrives/http500/internalError" in run
    from ngm3d.dashboard.server import ERROR_HTTP

    assert ERROR_HTTP["DRIVE_ERROR"] == 502 and ERROR_HTTP["DRIVE_BACKEND_UNAVAILABLE"] == 502  # never our own 500


def test_request_diagnostic_helpers():
    msg = "File not found: 1AbCdEfGhIjKlMnOpQrStUv for 'Secret Hole 7' by someone@example.org https://x.y/z"
    clean = sanitize_message(msg)
    assert "1AbCd" not in clean and "Secret" not in clean and "@" not in clean and "https" not in clean
    assert request_id(HttpErr(500, headers={"x-guploader-uploadid": "ABC-123 <x>"})) == "ABC-123x"
    assert request_id(HttpErr(500)) is None
    d = describe_request("files.list", {"q": "'a' in parents and trashed = false", "corpora": "user", "pageSize": 100,
                                        "fields": "nextPageToken,files(id,name)", "pageToken": None}, "user")
    assert d["params"] == ["corpora", "fields", "pageSize", "q"] and d["q_parents"] == 1 and d["q_terms"] == 2
    assert "'a'" not in json.dumps(d)  # parameter names and sizes only, never values


# ----------------------------------------------------------------------------- connection test
class ProbeService(FakeService):
    """FakeService + about.get + ranged get_media + sheet export."""

    def about(self):
        svc = self

        class About:
            def get(self, **kw):
                return Req(svc, "about", kw)
        return About()

    def respond(self, kind, kw):
        if kind in ("about", "get_media", "export_media"):
            self.scripted(kind, kw)
            return {"about": {"kind": "drive#about"}, "get_media": b"A" * 10, "export_media": b"PK" + b"x" * 30}[kind]
        out = super().respond(kind, kw)
        if kind == "list" and MINIMAL in kw.get("fields", ""):
            out = {**out, "files": [{k: m[k] for k in ("id", "name", "mimeType") if k in m} for m in out["files"]]}
        return out


TOKEN_OK = {"key": "token", "status": "OK", "detail": "test token"}


def run_test(svc, token=TOKEN_OK):
    return connection_test(connector(svc), URL, token=token, diag_id="t1")


def steps_of(report):
    return {s["key"]: s for s in report["steps"]}


def test_connection_test_all_steps_ok():
    svc = ProbeService()
    rep = run_test(svc)
    st = steps_of(rep)
    assert [s["key"] for s in rep["steps"]] == list(STEPS)
    assert {k: s["status"] for k, s in st.items()} == {"token": "OK", "about": "OK", "folder": "OK", "children": "OK",
                                                         "subfolder": "OK", "read_file": "OK"}
    assert rep["ok"] and rep["failed_step"] is None and rep["conclusion"]["code"] == "ALL_OK"
    variants = {v["variant"]: v for v in st["children"]["variants"]}
    assert list(variants) == list(VARIANTS) and variants["shared_drive"]["status"] == "SKIPPED"
    minimal = next(kw for k, kw in svc.calls if k == "list" and MINIMAL in kw["fields"])
    assert minimal == {"q": f"'{ROOT}' in parents and trashed = false", "corpora": "user", "spaces": "drive",
                       "supportsAllDrives": True, "includeItemsFromAllDrives": True, "pageSize": 100,
                       "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType)"}
    v42 = next(kw for k, kw in svc.calls if k == "list" and kw.get("pageSize") == 1000)
    assert "not mimeType contains 'video/'" in v42["q"] and "capabilities" in v42["fields"]
    media = [(i, h) for i, ((k, kw), (_, h)) in enumerate(zip(svc.calls, svc.headers)) if k == "get_media"]
    assert len(media) == 1 and media[0][1]["Range"] == "bytes=0-65535"  # first bytes only
    assert "10 bytes read in memory and discarded" in st["read_file"]["detail"]
    assert "DH01" in st["subfolder"]["detail"]
    assert ROOT not in json.dumps(rep) and "AAAA" not in json.dumps(rep)  # no Drive IDs in the report


def test_connection_test_minimal_listing_internal_error():
    svc = ProbeService(rules=[(lambda k, kw: k == "list", internal_error("rid-9"), 999)])
    rep = run_test(svc)
    st = steps_of(rep)
    assert st["about"]["status"] == "OK" and st["folder"]["status"] == "OK"  # independent steps still ran
    assert st["children"]["status"] == "FAILED" and rep["failed_step"] == "children"
    err = st["children"]["error"]
    assert (err["http_status"], err["reason"], err["category"], err["request_id"]) == (500, "internalError", "backend",
                                                                                       "rid-9")
    assert st["subfolder"]["status"] == "SKIPPED" and st["read_file"]["status"] == "SKIPPED"
    assert rep["conclusion"]["code"] == "LIST_BACKEND_ERROR" and "Google" in rep["conclusion"]["message"]
    assert all(v["attempts"] <= 2 for v in st["children"]["variants"] if v["status"] != "SKIPPED")


def test_connection_test_identifies_the_v42_request_shape():
    v42 = lambda k, kw: k == "list" and kw.get("pageSize") == 1000  # noqa: E731
    rep = run_test(ProbeService(rules=[(v42, internal_error(), 999)]))
    st = steps_of(rep)
    assert st["children"]["status"] == "WARNING" and rep["conclusion"]["code"] == "REQUEST_SHAPE"
    failed = [v["variant"] for v in st["children"]["variants"] if v["status"] == "FAILED"]
    assert failed == ["v42_request"]


def test_connection_test_steps_are_independent():
    svc = ProbeService(rules=[(lambda k, kw: k == "get", lambda: gerr(404, "notFound"), 999)])
    rep = run_test(svc, token={"key": "token", "status": "FAILED", "detail": "expired"})
    st = steps_of(rep)
    assert st["folder"]["status"] == "FAILED" and st["children"]["status"] == "OK"  # listed by the link's ID
    assert rep["conclusion"]["code"] == "TOKEN_INVALID" and rep["failed_step"] == "token"


def test_connection_test_time_budget(monkeypatch):
    from ngm3d import config

    cfg = config.system()
    gd = {**cfg["google_drive"], "connection_test": {**cfg["google_drive"]["connection_test"], "budget_s": 0}}
    monkeypatch.setattr(config, "system", lambda: {**cfg, "google_drive": gd})
    svc = ProbeService()
    rep = run_test(svc)
    assert rep["conclusion"]["code"] == "TIME_BUDGET" and svc.calls == []


# ----------------------------------------------------------------------------- dashboard endpoint
def test_drive_test_endpoint_demo_mode_not_available(start):
    srv, base = start(DEMO)
    b = Browser(base)
    code, r = b.post("/api/drive-test", {"source_url": URL})
    assert code == 400 and r["error_code"] == "NOT_AVAILABLE"
    code, r = b.post("/api/drive-test", {"source_url": URL}, csrf=False)
    assert code == 403


def test_drive_test_endpoint_signed_in(start, caplog):
    google = FakeGoogle()
    svc = ProbeService()
    srv, base = start(OAUTH_ENV, oauth_http=google,
                      connector_factory=lambda s: GoogleDriveConnector(svc, user_email=s.user))
    b = Browser(base)
    code, r = b.post("/api/drive-test", {"source_url": URL})
    assert code == 401  # signed-in users only
    _sign_in(b, google)
    with caplog.at_level(logging.INFO):
        code, r = b.post("/api/drive-test", {"source_url": URL})
    assert code == 200 and r["ok"] and r["conclusion"]["code"] == "ALL_OK"
    token = r["steps"][0]
    assert token["status"] == "OK" and token["scopes"] == ["drive.readonly", "email", "openid"]
    assert 3000 < token["expires_in_s"] <= 3600
    code, r = b.post("/api/drive-test", {"source_url": "https://example.com/x"})
    assert code == 400 and r["error_code"] == "INVALID_INPUT"
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "drive test diag=" in text and ROOT not in text and "test-access-token-value" not in text


def test_connection_test_i18n_keys():
    from tests.test_dashboard import _i18n_keys

    mn, en = _i18n_keys()
    need = ({f"dts_{s}" for s in STEPS} | {f"dtv_{v}" for v in VARIANTS} | {f"dtc_{c.lower()}" for c in CONCLUSIONS}
            | {f"dtr_{r}" for r in ("ok", "failed", "skipped", "warning")} | {"drive_test", "drive_test_title"})
    assert need - mn == set() and need - en == set()
