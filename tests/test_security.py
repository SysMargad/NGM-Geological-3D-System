"""No persistent storage anywhere, cloud-only real data, credential handling, secret scanning,
repository hygiene (no data files) and least-privilege workflows."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from ngm3d import cli
from ngm3d.cloud_guard import LocalDataStorageError, cloud_temp_dir, detect_cloud_environment, require_cloud
from ngm3d.connectors import InMemoryConnector
from ngm3d.connectors.base import SourceAccessError
from ngm3d.util import scrub_secrets
from tests.conftest import run
from tests.fixtures import synthetic as syn

REPO = Path(__file__).resolve().parents[1]
CLOUD_MARKERS = ("GITHUB_ACTIONS", "CODESPACES", "NGM_APPROVED_CLOUD_ENV", "K_SERVICE", "RENDER")
# Fake credentials are assembled at runtime so this file itself never matches the scanner.
FAKE_GH = "ghp" + "_" + "A1b2C3d4" * 5
FAKE_KEY = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END " + "PRIVATE KEY-----"
FAKE_OAUTH = "ya29" + "." + "x" * 40
FAKE_CLIENT_SECRET = "GOCSPX" + "-" + "Ab1" * 9


@pytest.fixture
def local_machine(monkeypatch):
    for m in CLOUD_MARKERS:
        monkeypatch.delenv(m, raising=False)


# ------------------------------------------------------------------ cloud guard
def test_local_machine_is_not_cloud():
    assert detect_cloud_environment({}) is None
    with pytest.raises(LocalDataStorageError):
        require_cloud("process data", {})


@pytest.mark.parametrize("marker,value", [("GITHUB_ACTIONS", "true"), ("CODESPACES", "true"),
                                          ("NGM_APPROVED_CLOUD_ENV", "true"), ("K_SERVICE", "ngm-dashboard"),
                                          ("RENDER", "true")])
def test_cloud_markers_accepted(marker, value):
    assert require_cloud("process data", {marker: value}) == marker


def test_false_markers_rejected():
    assert detect_cloud_environment({"GITHUB_ACTIONS": "false", "CODESPACES": "0", "K_SERVICE": " "}) is None


@pytest.mark.parametrize("cmd", [["process", "--source-url", syn.ALPHA_URL],
                                 ["check-source", "--source-url", syn.ALPHA_URL]])
def test_cli_real_data_commands_refuse_locally(local_machine, tmp_path, monkeypatch, cmd):
    monkeypatch.chdir(tmp_path)
    assert cli.main(cmd) == 2
    assert list(tmp_path.iterdir()) == []  # nothing downloaded, nothing written


@pytest.mark.parametrize("mode", ["oauth", "service_account"])
def test_cli_serve_real_modes_refuse_locally(local_machine, monkeypatch, mode):
    monkeypatch.setenv("NGM_AUTH_MODE", mode)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "x.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "test-only")
    monkeypatch.setenv("NGM_PUBLIC_URL", "http://localhost:8050")
    monkeypatch.setenv("NGM_ALLOWED_DOMAINS", "example.org")
    monkeypatch.setenv("NGM_ACCESS_GATE", "iap")
    monkeypatch.setenv("NGM_IAP_AUDIENCE", "/projects/1/x")
    assert cli.main(["serve", "--port", "0"]) == 2


def test_cli_serve_bad_configuration_exit_code(local_machine, monkeypatch):
    monkeypatch.setenv("NGM_AUTH_MODE", "oauth")
    for k in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "NGM_PUBLIC_URL"):
        monkeypatch.delenv(k, raising=False)
    assert cli.main(["serve", "--port", "0"]) == 3


def test_cloud_temp_dir_removed_on_success_and_failure(isolated_tempdir):
    with cloud_temp_dir() as d:
        (d / "x.bin").write_bytes(b"1")
        ro = d / "sub" / "readonly.bin"
        ro.parent.mkdir()
        ro.write_bytes(b"1")
        os.chmod(ro, 0o444)
    assert not d.exists()
    with pytest.raises(RuntimeError):
        with cloud_temp_dir() as d2:
            (d2 / "y.bin").write_bytes(b"1")
            raise RuntimeError("boom")
    assert not d2.exists()
    assert list(isolated_tempdir.iterdir()) == []


def test_processing_writes_nothing_anywhere(isolated_tempdir, tmp_path, monkeypatch):
    """Source files are processed in memory: no temp files, no output files, no archive."""
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)
    con = InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files())
    res = run(con, syn.ALPHA_URL)
    assert res.ok
    assert list(isolated_tempdir.iterdir()) == [] and list(work.iterdir()) == []
    res.release_tables()
    assert res.base_tables == {} and res.payload is None and res.payload_gz  # only the browser artifacts stay


def test_no_storage_code_left_in_engine():
    src = "\n".join(p.read_text(encoding="utf-8") for p in (REPO / "src").rglob("*.py"))
    for gone in ("to_parquet", "to_csv(", "ArchiveManager", "registry.json", "write_bytes(", "write_text(",
                 "git commit", "open(\"w", "sqlite3", "shelve", "pickle.dump"):
        assert gone not in src, gone
    assert not (REPO / "src" / "ngm3d" / "archive").exists()
    assert not (REPO / "src" / "ngm3d" / "pipeline.py").exists()


# ------------------------------------------------------------------ credentials
def test_scrub_secrets():
    text = (f"token {FAKE_GH} key {FAKE_KEY} oauth {FAKE_OAUTH} json \"private_key\": \"abc\" "
            f"client_secret={FAKE_CLIENT_SECRET} Authorization: Bearer abc.def")
    out = scrub_secrets(text)
    for s in (FAKE_GH, "PRIVATE KEY", FAKE_OAUTH, "abc", FAKE_CLIENT_SECRET, "abc.def"):
        assert s not in out, s


def test_secret_never_in_result():
    class LeakyConnector(InMemoryConnector):
        def list_files(self, root):
            raise SourceAccessError("DRIVE_ERROR", f"upstream said: Authorization: Bearer {FAKE_OAUTH} {FAKE_GH}")

    res = run(LeakyConnector(syn.ALPHA_FOLDER_ID, "x", {}), syn.ALPHA_URL)
    assert res.status == "FAILED" and res.error_code == "DRIVE_ERROR"
    assert FAKE_OAUTH not in res.message and FAKE_GH not in res.message


def test_unexpected_error_reports_no_internals(caplog):
    class Broken(InMemoryConnector):
        def list_files(self, root):
            raise KeyError(f"secret {FAKE_OAUTH}")

    res = run(Broken(syn.ALPHA_FOLDER_ID, "x", {}), syn.ALPHA_URL)
    assert res.status == "FAILED" and "Nothing was stored" in res.message
    assert FAKE_OAUTH not in res.message and FAKE_OAUTH not in caplog.text


def test_missing_or_bad_credentials_reported_without_content(monkeypatch):
    from ngm3d.connectors.gdrive import GoogleDriveConnector

    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    with pytest.raises(SourceAccessError) as e1:
        GoogleDriveConnector.from_env()
    assert e1.value.code == "NO_CREDENTIALS"
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "{not json " + FAKE_KEY)
    with pytest.raises(SourceAccessError) as e2:
        GoogleDriveConnector.from_env()
    assert e2.value.code == "BAD_CREDENTIALS" and "PRIVATE KEY" not in e2.value.message


def test_drive_scope_is_readonly():
    from ngm3d import config

    gd = config.system()["google_drive"]
    assert gd["scopes"] == ["https://www.googleapis.com/auth/drive.readonly"]
    assert set(gd["oauth_identity_scopes"]) <= {"openid", "email"}


def test_drive_connector_has_no_write_calls():
    src = (REPO / "src" / "ngm3d" / "connectors" / "gdrive.py").read_text(encoding="utf-8")
    for call in ("files().create", "files().update", "files().delete", "files().copy", "files().emptyTrash",
                 "files().modifyLabels", "permissions()", "drives()", "MediaFileUpload", "MediaIoBaseUpload"):
        assert call not in src, call
    used = set(re.findall(r"files\(\)\.(\w+)\(", src))
    assert used <= {"get", "list", "export_media", "get_media"}, used


def test_frontend_holds_no_credentials():
    static = REPO / "src" / "ngm3d" / "dashboard" / "static"
    text = "\n".join(p.read_text(encoding="utf-8") for p in static.glob("*.*"))
    for s in ("client_secret", "access_token", "GOOGLE_OAUTH", "private_key", "apiKey", "googleapis.com/auth"):
        assert s not in text, s


def test_secret_scanner_detects_and_repository_is_clean(tmp_path):
    (tmp_path / "leak.txt").write_text(f"x = '{FAKE_GH}'\n{FAKE_KEY}\n{FAKE_CLIENT_SECRET}\n")
    hits = cli.scan_secrets(tmp_path)
    assert any("github_token" in h for h in hits) and any("private_key" in h for h in hits)
    assert any("google_oauth_client_secret" in h for h in hits)
    assert cli.scan_secrets(REPO) == []


# ------------------------------------------------------------------ repository hygiene
def test_check_repo_flags_data_files(tmp_path):
    for name in ("collar.xlsx", "pxrf.csv", "model.json.gz", "shot.png", "out/report.html", "x.parquet",
                 "src/ngm3d/dashboard/static/index.html", "README.md", "src/a.py"):
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    bad = set(cli.check_repo(tmp_path))
    assert bad == {"collar.xlsx", "pxrf.csv", "model.json.gz", "shot.png", "out/report.html", "x.parquet"}


def test_repository_contains_no_data_files():
    assert cli.check_repo(REPO) == []


def test_gitignore_blocks_credentials_and_data():
    gi = (REPO / ".gitignore").read_text(encoding="utf-8")
    for pat in (".env", "*.pem", "*service_account*.json", "*credentials*.json", "token.json",
                "*.xlsx", "*.csv", "*.parquet", "*.json.gz", "datasets/"):
        assert pat in gi, pat
    di = (REPO / ".dockerignore").read_text(encoding="utf-8")
    for pat in ("tests", ".env", "*credentials*.json", "*.xlsx", "*.csv"):
        assert pat in di, pat


def test_container_runs_unprivileged_without_data():
    df = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "USER ngm" in df and "COPY src" in df and "COPY config" in df
    assert "COPY tests" not in df and "COPY . " not in df and "ENV GOOGLE" not in df


# ------------------------------------------------------------------ workflows
def _workflows():
    return {p.name: p.read_text(encoding="utf-8") for p in (REPO / ".github" / "workflows").glob("*.yml")}


def test_workflows_least_privilege_and_no_injection():
    wfs = _workflows()
    assert set(wfs) == {"ci.yml", "real_data_test.yml", "deploy_cloud_run.yml"}
    for name, text in wfs.items():
        assert "permissions:" in text, name
        assert "contents: write" not in text, name  # no workflow commits anything
        # user-controlled inputs are never expanded inside shell scripts
        for block in re.findall(r"run: \|\n((?:\s{10,}.*\n?)+)", text):
            assert "${{ inputs." not in block and "${{ github.event" not in block, name
        for line in re.findall(r"run: (?!\|)(.*)", text):
            assert "${{" not in line, (name, line)
        assert "upload-artifact" not in text and "actions/cache" not in text, name  # nothing kept
        assert "git push" not in text and "git commit" not in text, name


def test_workflows_are_valid_yaml_and_manual_where_required():
    """An unparsable workflow makes GitHub report a failed run on every push."""
    import yaml

    for name, text in _workflows().items():
        wf = yaml.safe_load(text)
        assert isinstance(wf, dict) and wf.get("jobs"), name
        triggers = wf.get("on", wf.get(True))  # PyYAML reads the key `on` as True
        if name in ("real_data_test.yml", "deploy_cloud_run.yml"):
            assert set(triggers) == {"workflow_dispatch"}, name  # never on push


def test_real_data_workflow_is_private_and_counts_only():
    text = _workflows()["real_data_test.yml"]
    assert "github.event.repository.private == true" in text
    assert "::add-mask::" in text and "workflow_dispatch" in text
    assert "secrets.GOOGLE_SERVICE_ACCOUNT_JSON" in text and "env:" in text


def test_deploy_requires_approval_and_verifies_url():
    text = _workflows()["deploy_cloud_run.yml"]
    assert "vars.NGM_CLOUD_RUN_APPROVED == 'true'" in text  # no paid hosting without approval
    assert "--max-instances 1" in text  # sessions live in one instance's memory
    assert "--set-secrets" in text and "GOCSPX" not in text  # secrets come from Secret Manager
    assert "/healthz" in text and "workload_identity_provider" in text and "credentials_json" not in text


def test_render_blueprint_holds_no_secrets_or_storage():
    import yaml

    bp = yaml.safe_load((REPO / "render.yaml").read_text(encoding="utf-8"))
    (svc,) = bp["services"]
    assert svc["type"] == "web" and svc["runtime"] == "docker" and svc["healthCheckPath"] == "/healthz"
    assert svc["numInstances"] == 1  # sessions live in one instance's memory
    assert "disk" not in svc and "databases" not in bp  # nothing is stored
    env = {e["key"]: e for e in svc["envVars"]}
    assert env["NGM_AUTH_MODE"]["value"] == "oauth"
    for secret in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "NGM_ALLOWED_DOMAINS"):
        assert env[secret].get("sync") is False and "value" not in env[secret]  # entered in Render, not here
    # v5.0: the DEM repository link(s) and project aliases are deployment settings - declared, never written here
    for key in ("NGM_DEM_REPOSITORY_URLS", "NGM_PROJECT_ALIASES"):
        assert env[key].get("sync") is False and "value" not in env[key]
    assert "NGM_GOOGLE_MAPS_ENABLED" not in env  # the optional map is never switched on by the Blueprint


def test_env_secret_never_printed(capsys, local_machine, monkeypatch):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", FAKE_KEY)
    cli.main(["check-source", "--source-url", syn.ALPHA_URL])
    out = capsys.readouterr()
    assert "PRIVATE KEY" not in out.out + out.err
