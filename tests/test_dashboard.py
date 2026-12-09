"""Standard template consistency, element selector, static template integrity.
(The live service itself is tested in tests/test_server.py.)"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from ngm3d.engine import STAGE_GROUPS, STAGE_STATUSES, STAGES
from ngm3d.terrain.build import BUDGET_PURPOSES, COLLAR_STATUSES, DEM_CHECKS, OUTCOMES, STATUS_EXTRA
from ngm3d.normalization.overrides import TABLE_KINDS
from ngm3d.visualization import decode_payload
from ngm3d.visualization.model import correlation_log10

REPO = Path(__file__).resolve().parents[1]
STATIC = REPO / "src" / "ngm3d" / "dashboard" / "static"
# Names of the synthetic fixtures must never appear in the engine, the template, the
# configuration or the deployment files (nothing project-specific is hardcoded).
FIXTURE_STRINGS = ("FXDH", "BRC-0", "Fixture", "Beta Ridge")
# Names of real projects are confidential and are never written in the repository - not even in
# this test. They are supplied at run time (comma separated), e.g. from a CI secret.
CONFIDENTIAL_TERMS = tuple(t.strip() for t in os.environ.get("NGM_CONFIDENTIAL_TERMS", "").split(",") if t.strip())


def _repo_text_files():
    skip = {".venv", "venv", ".git", ".pytest_cache", "__pycache__"}
    return [p for p in REPO.rglob("*") if p.is_file() and not skip & set(p.parts)
            and p.suffix.lower() in (".py", ".md", ".yml", ".yaml", ".json", ".toml", ".txt", ".js", ".css",
                                     ".html", "")]


def payload(result):
    return result.model_config, decode_payload(result.payload_gz)


# ------------------------------------------------------------------ one template for every dataset
def test_same_template_and_schema_for_different_datasets(alpha_result, beta_result):
    ca, pa = payload(alpha_result)
    cb, pb = payload(beta_result)
    assert ca["template_id"] == cb["template_id"] == pa["template"] == pb["template"] == "NGM-3D-v1"
    assert set(pa) == set(pb)
    assert set(ca) == set(cb)
    assert set(pa["readings"]) == set(pb["readings"])
    assert pa["schema"] == pb["schema"]
    assert ca["payload"] == cb["payload"] == "api/model"  # served from the session, never a file


def test_repository_never_names_confidential_projects():
    """The repository may become public: real project names, hole prefixes and folder IDs never
    appear in it (code, tests, docs, workflows)."""
    if not CONFIDENTIAL_TERMS:
        pytest.skip("NGM_CONFIDENTIAL_TERMS not set (configured as a CI secret)")
    for p in _repo_text_files():
        text = p.read_text(encoding="utf-8", errors="ignore").lower()
        for term in CONFIDENTIAL_TERMS:
            assert term.lower() not in text, f"{p.relative_to(REPO)} contains a confidential term"


def test_template_and_engine_contain_no_project_specific_code():
    files = (list(STATIC.glob("*")) + list((REPO / "src").rglob("*.py")) + list((REPO / "config").glob("*.yaml"))
             + [REPO / "Dockerfile"] + list((REPO / ".github").rglob("*.yml")))
    for p in files:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        for s in FIXTURE_STRINGS + CONFIDENTIAL_TERMS:
            assert s not in text, f"{p.name} contains a project-specific string"


def test_payload_columns_consistent(alpha_result):
    _, p = payload(alpha_result)
    n = len(p["readings"]["hole"])
    assert n > 0
    for k, col in p["readings"].items():
        assert len(col) == n, k
    for el, arr in p["values"].items():
        assert len(arr) == n, el
        assert all(i < n for i in p["lod"][el])
    t = p["traces"]
    assert len({len(v) for v in t.values()}) == 1


def test_payload_values_only_from_valid_readings(alpha_result):
    _, p = payload(alpha_result)
    st = [p["statuses"][i] for i in p["readings"]["status"]]
    for el, arr in p["values"].items():
        for s, v in zip(st, arr):
            if v is not None:
                assert s in ("VALID", "RELATIVE_ONLY"), (el, s)
    # absolute and relative readings are never mixed: relative ones carry no absolute Z
    for s, z in zip(st, p["readings"]["z"]):
        if s == "RELATIVE_ONLY":
            assert z is None


def test_payload_excludes_unplaceable_readings(alpha_result):
    _, p = payload(alpha_result)
    reasons = {p["reasons"][i] for i in p["readings"]["reason"] if i >= 0}
    assert "INCORRECT_HOLE_ID" not in reasons and "DEPTH_GT_EOH" not in reasons


def test_payload_marks_synthetic_and_carries_no_credentials(alpha_result):
    _, p = payload(alpha_result)
    assert p["dataset"]["synthetic"] is True
    text = repr(p)
    for k in ("access_token", "client_secret", "private_key", "Authorization"):
        assert k not in text


# ------------------------------------------------------------------ element selector
def test_element_selector_lists_detected_elements(alpha_result, beta_result):
    ca, pa = payload(alpha_result)
    cb, pb = payload(beta_result)
    assert set(ca["elements"]) == {"Al", "As", "Ca", "Cu", "Fe", "K", "Mg", "Mn", "Mo", "P", "Pb", "S", "Si", "Ti", "Zn"}
    assert set(cb["elements"]) == {"Cu", "Fe", "Fe2O3", "Mo", "SiO2", "W"}  # oxides kept separate from elements
    assert {e["id"]: e["type"] for e in pb["elements"]}["SiO2"] == "OXIDE"
    for cfg, p in ((ca, pa), (cb, pb)):
        assert cfg["default_element"] in cfg["elements"]
        assert set(cfg["anomaly_thresholds_ppm"]) == set(cfg["elements"])
        assert "NOT an economic cut-off" in cfg["anomaly_threshold_note"]
        valid_counts = [e["valid"] for e in p["elements"]]
        assert valid_counts == sorted(valid_counts, reverse=True)  # most complete element first


def test_anomaly_threshold_is_p95_of_valid_values(beta_result):
    import numpy as np

    cfg, p = payload(beta_result)
    cu = np.array([v for v in p["values"]["Cu"] if v is not None])
    assert cfg["anomaly_thresholds_ppm"]["Cu"] == pytest.approx(np.percentile(cu, 95), rel=1e-4)


def test_correlation_helper(beta_result):
    _, p = payload(beta_result)
    m = correlation_log10(p, ["Fe", "Cu"])
    assert m[0, 0] == pytest.approx(1.0)


# ------------------------------------------------------------------ static template integrity
def _i18n_keys():
    text = (STATIC / "i18n.js").read_text(encoding="utf-8")
    mn = text[text.index("mn: {"):text.index("en: {")]
    en = text[text.index("en: {"):]
    keys = lambda block: set(re.findall(r'(?:^|[\s{,])([a-z][a-z0-9_]*)\s*:\s*"', block))  # noqa: E731
    return keys(mn), keys(en)


def test_i18n_dictionaries_complete():
    mn, en = _i18n_keys()
    assert mn == en, (mn ^ en)
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r'data-i18n(?:-ph)?="([a-z0-9_]+)"', html)) | set(re.findall(r'\bt\("([a-z0-9_]+)"\)', js))
    assert used - mn == set(), used - mn


def test_i18n_covers_dynamic_keys():
    """Keys app.js builds at runtime (progress stages, table kinds, auth error codes...)."""
    mn, _ = _i18n_keys()
    auth_src = (REPO / "src" / "ngm3d" / "dashboard" / "auth.py").read_text(encoding="utf-8")
    server_src = (REPO / "src" / "ngm3d" / "dashboard" / "server.py").read_text(encoding="utf-8")
    auth_codes = set(re.findall(r'AuthError\("([A-Z_]+)"', auth_src + server_src))
    assert auth_codes >= {"NOT_ALLOWED", "OAUTH_STATE", "DRIVE_SCOPE_NOT_GRANTED", "SCOPE_TOO_BROAD"}
    expected = ({f"st_{s}" for s in STAGES} | {"st_done", "st_failed"} | {f"kind_{k}" for k in TABLE_KINDS}
                | {"dip_negative_down", "dip_positive_down", "map_missing_collar", "map_missing_pxrf",
                   "map_reason_unknown_table", "map_reason_missing_columns", "map_reason_unplaced_readings",
                   "map_xy_help", "map_xy_swapped", "auth_failed"}
                | {f"auth_{c.lower()}" for c in auth_codes}
                # v4.4: stage report (A-G and their statuses), discovery plan modes, terrain status
                | {f"stg_{k.lower()}" for k, _, _ in STAGE_GROUPS} | {f"sts_{x.lower()}" for x in STAGE_STATUSES}
                | {f"plan_mode_{m}" for m in ("targeted", "drilling_root", "full")} | {"tstat_not_started"}
                | {"tstat_unsupported_runtime", "tstat_resource_limit"} | {f"tout_{o.lower()}" for o in OUTCOMES}
                # v5.1: DEM checks, read-budget purposes, collar-elevation and extra terrain statuses
                | {f"chk_{c}" for c in DEM_CHECKS} | {f"bud_{b}" for b in BUDGET_PURPOSES}
                | {f"cst_{c.lower()}" for c in COLLAR_STATUSES} | {f"tout_{o.lower()}" for o in STATUS_EXTRA})
    assert expected - mn == set(), expected - mn


def test_app_element_ids_exist_in_template():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html)) | set(re.findall(r'id="([A-Za-z0-9_-]+)"', js))
    used = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', js))
    assert used - ids == set(), used - ids


def test_template_has_required_layout():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for el in ('id="fUrl"', 'id="btnGenerate"', 'id="btnNew"', 'id="btnRefresh"', 'id="btnClear"',
               'id="viewport"', 'data-tab="stats"', 'data-tab="profile"', 'data-tab="qaqc"', 'data-tab="source"',
               'data-cam="reset"', 'data-cam="top"', 'data-cam="north"', 'data-cam="iso"', 'id="cElement"',
               'id="cHoles"', 'id="cScale"', 'id="cThr"', 'id="cDmin"', 'id="cGmin"', 'id="cInst"', 'id="cArea"',
               'id="sValid"', 'id="mapModal"'):
        assert el in html, el
    assert "NGM | Geological 3D Dashboard" in html


def test_template_loads_local_plotly_only():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "vendor/plotly.min.js" in html
    assert not re.search(r'<script[^>]+src="https?://', html)  # no CDN: works on a private host


def test_template_never_injects_raw_data_html():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "eval(" not in js and "new Function" not in js
    assert "document.write" not in js


def test_browser_never_persists_geological_data():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "indexedDB" not in js and "caches." not in js and "serviceWorker" not in js
    # localStorage holds display preferences only; sessionStorage only the return hash for sign-in
    for m in re.finditer(r"localStorage\.setItem\(([^,]+),\s*([^)]+)\)", js):
        assert "prefs" in m.group(1).lower() or "PREFS" in m.group(1), m.group(0)
        assert "prefs" in m.group(2).lower(), m.group(0)
    for m in re.finditer(r"sessionStorage\.setItem\(([^,]+),", js):
        assert "return" in m.group(1), m.group(0)
