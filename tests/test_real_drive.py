"""Real-data integration tests: actual Google Drive folders, read-only, processed in memory.

They run ONLY when all of these hold (otherwise they are skipped, never "passed"):
  * an approved cloud environment (GitHub Actions / Codespaces / Cloud Run) - never a local PC
  * GOOGLE_SERVICE_ACCOUNT_JSON: a read-only service account the folders are shared with
  * NGM_REAL_DRIVE_URL (and optionally NGM_REAL_DRIVE_URL_2, NGM_REAL_HOLES)

Use the "Real-data integration test" workflow. Assertions and output are about COUNTS and
STRUCTURE only: no values, coordinates, hole IDs or names are printed, written or stored.
"""

from __future__ import annotations

import json
import os

import pytest

from ngm3d.cloud_guard import detect_cloud_environment
from ngm3d.engine import ProcessRequest, process

pytestmark = pytest.mark.real_data

URL = os.environ.get("NGM_REAL_DRIVE_URL", "").strip()
URL_2 = os.environ.get("NGM_REAL_DRIVE_URL_2", "").strip()
HOLES = [h.strip() for h in os.environ.get("NGM_REAL_HOLES", "").split(",") if h.strip()] or None

needs_real = pytest.mark.skipif(
    not (URL and os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") and detect_cloud_environment()),
    reason="real-data test: needs NGM_REAL_DRIVE_URL, GOOGLE_SERVICE_ACCOUNT_JSON and an approved cloud environment")


def _connector():
    from ngm3d.connectors.gdrive import GoogleDriveConnector

    return GoogleDriveConnector.from_env()


def _report(label, res):
    # counts only (safe for CI logs)
    print(f"[{label}]", json.dumps(res.counts(), ensure_ascii=False))


@pytest.fixture(scope="module")
def first():
    res = process(_connector(), ProcessRequest(source_url=URL, holes=HOLES))
    _report("first", res)
    return res


def _snapshot(path):
    return {os.path.join(r, f) for r, _, fs in os.walk(path) for f in fs}


@needs_real
def test_real_dataset_builds_live_model(first, tmp_path, monkeypatch):
    assert first.status == "MODEL_READY", f"{first.status} [{first.error_code}]"
    s = first.summary
    assert s["holes_in_3d"] > 0 and s["readings_valid"] > 0 and s["values_valid"] > 0
    assert s["elements"], "no element detected"
    assert first.source["type"] == "google_drive"
    p = first.payload
    assert p["template"] == "NGM-3D-v1" and p["dataset"]["synthetic"] is False
    assert len(p["readings"]["hole"]) > 0 and first.payload_gz
    if HOLES and not any(c in h for h in HOLES for c in "*?"):
        assert len(p["holes"]) <= len(HOLES)  # the hole filter limited the model
    # QA/QC was computed on the real data
    assert first.qaqc_report["summary"]["readings_total"] == s["readings_total"]
    assert all(t in first.report_md for t in ("## 1.", "pXRF"))


@needs_real
def test_real_refresh_reads_current_state(first, isolated_tempdir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = _snapshot(tmp_path)
    again = process(_connector(), ProcessRequest(source_url=URL, holes=HOLES))
    _report("refresh", again)
    assert again.ok
    assert again.manifest["listed_at"] >= first.manifest["listed_at"]
    if again.manifest["fingerprint"] == first.manifest["fingerprint"]:
        assert again.summary["readings_total"] == first.summary["readings_total"]
    # processing wrote nothing: no temp files, no working-directory output
    assert _snapshot(tmp_path) == before and not any(isolated_tempdir.iterdir())


@needs_real
@pytest.mark.skipif(not URL_2, reason="no second real dataset link (NGM_REAL_DRIVE_URL_2)")
def test_real_second_dataset_same_template(first):
    second = process(_connector(), ProcessRequest(source_url=URL_2))
    _report("second", second)
    assert second.status == "MODEL_READY", f"{second.status} [{second.error_code}]"
    assert second.source["id"] != first.source["id"]
    assert second.model_config["template_id"] == first.model_config["template_id"] == "NGM-3D-v1"
    assert set(second.payload) == set(first.payload)
    assert set(second.payload["readings"]) == set(first.payload["readings"])
