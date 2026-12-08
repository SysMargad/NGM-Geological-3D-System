"""Acceptance tests A, B, C - on SYNTHETIC fixtures, not real exploration data.

A: a Drive folder link -> a 3D model built live in memory, in the standard template.
B: a structurally different dataset through the same engine and template, no code change.
C: refresh reads the CURRENT source: changed data gives a changed model, nothing is versioned.
Every test also proves that processing created no file anywhere.
(Real Google Drive data is tested separately in tests/test_real_drive.py, cloud only.)
"""

from __future__ import annotations

import os

import pandas as pd

from ngm3d.connectors import InMemoryConnector
from ngm3d.visualization import decode_payload
from tests.conftest import run
from tests.fixtures import synthetic as syn


def alpha(**kw):
    return InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files(**kw))


def beta():
    return InMemoryConnector(syn.BETA_FOLDER_ID, syn.BETA_NAME, syn.beta_files())


def _snapshot(*dirs):
    out = set()
    for d in dirs:
        for root, _, files in os.walk(d):
            out.update(os.path.join(root, f) for f in files)
    return out


def test_A_initial_dataset(isolated_tempdir, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = _snapshot(tmp_path)
    res = run(alpha(), syn.ALPHA_URL)
    assert res.status == "MODEL_READY", res.message
    assert res.project_name == syn.ALPHA_NAME

    s = res.summary
    # the PDF log is listed (its name still counts for hole discovery) but not kept as a data file
    assert s["source_files"] == 12 and s["holes_collar"] == 6 and s["holes_in_3d"] == 5
    assert s["readings_total"] == 220
    assert (s["readings_valid"], s["readings_relative_only"], s["readings_qc"], s["readings_excluded"]) == (179, 34, 3, 4)
    # v4.5: the .csv and Google Sheet copies of FXDH2602's .xlsx export are equivalent exports - read
    # once (listed as EQUIVALENT_EXPORT), so no reading-level duplicates remain to remove
    assert s["export_duplicates_removed"] == 0 and s["repeat_readings"] == 22
    eq = [r for r in res.manifest["discovery"] if r.get("status") == "EQUIVALENT_EXPORT"]
    assert len(eq) == 2 and sum(r["path"].endswith(".csv") for r in eq) == 1
    assert sum(r["mime_type"] == "application/vnd.google-apps.spreadsheet" for r in eq) == 1  # the Google Sheet copy
    assert all("FXDH2602_Core_pXRF_Vanta-(0-40m)" in r["path"] and "equivalent export" in r["reason"] for r in eq)
    assert s["values_unit_unknown"] == 40
    assert s["areas"] == ["Alpha North", "Alpha South", "FXDH"]

    m = res.manifest
    assert m["source"]["id"] == syn.ALPHA_FOLDER_ID and len(m["files"]) == 12
    assert all(f["file_id"] and f["checksum"] for f in m["files"])

    for n in range(1, 10):
        assert f"## {n}." in res.report_md
    assert "STRAIGHT_ASSUMED" in res.report_md and "not stored" in res.report_md

    p = decode_payload(res.payload_gz)
    assert p == res.payload
    assert p["template"] == "NGM-3D-v1" and p["dataset"]["synthetic"] is True
    # 220 minus 7 without a position: 3 QC samples (no depth), unknown depth, wrong hole ID,
    # negative depth, beyond EOH
    assert len(p["holes"]) == 6 and len(p["readings"]["hole"]) == 213
    assert res.model_config["template_id"] == "NGM-3D-v1" and res.model_config["payload"] == "api/model"

    # nothing written anywhere: no archive, no temp files, no working-directory output
    assert _snapshot(tmp_path) == before
    assert not any(isolated_tempdir.iterdir())


def test_B_different_dataset_same_engine(alpha_result, isolated_tempdir):
    b = run(beta(), syn.BETA_URL)
    assert b.status == "MODEL_READY", b.message
    assert b.project_name == syn.BETA_NAME and b.source["id"] != alpha_result.source["id"]
    s = b.summary
    assert s["tables_by_kind"] == {"collar": 1, "survey": 1, "pxrf": 2, "geology": 1}
    assert s["holes_in_3d"] == 4 and s["readings_valid"] == 166 and s["survey_holes"] == 3
    assert s["elements"] == ["Cu", "Fe", "Fe2O3", "Mo", "SiO2", "W"]
    assert s["values_below_lod"] == 49
    assert len(b.table("geology")) > 0

    ca, cb = alpha_result.model_config, b.model_config
    assert ca["template_id"] == cb["template_id"] and set(ca) == set(cb)
    assert set(alpha_result.payload) == set(b.payload)  # same structure, different data
    assert alpha_result.payload["dataset"]["project_name"] != b.payload["dataset"]["project_name"]
    assert not any(isolated_tempdir.iterdir())


def test_C_refresh_reads_current_data(isolated_tempdir):
    first = run(alpha(), syn.ALPHA_URL)
    same = run(alpha(), syn.ALPHA_URL)
    assert first.ok and same.ok
    assert same.manifest["fingerprint"] == first.manifest["fingerprint"]
    assert same.summary["readings_total"] == first.summary["readings_total"] == 220

    # the source changed in Drive (new readings + corrected collar) -> refresh shows the change
    changed = run(alpha(extra_refresh=True, collar_update=True), syn.ALPHA_URL)
    assert changed.ok, changed.message
    assert changed.manifest["fingerprint"] != first.manifest["fingerprint"]
    assert changed.summary["readings_total"] == 229
    c1 = first.table("collar").set_index("Hole_ID")
    c2 = changed.table("collar").set_index("Hole_ID")
    assert c2.loc["FXDH2605", "Easting"] - c1.loc["FXDH2605", "Easting"] == 12.5
    r = changed.table("pxrf_3d_coordinates")
    assert pd.to_numeric(r[r["Hole_ID"] == "FXDH2601"]["Depth_m"]).max() == 49
    # no versions or history exist: each result describes the source as it is now
    assert not hasattr(changed, "version") and "versions" not in changed.manifest
    assert not any(isolated_tempdir.iterdir())


def test_hole_filter_limits_model(isolated_tempdir):
    res = run(alpha(), syn.ALPHA_URL, holes=["FXDH2601", "FXDH2602"])
    assert res.ok, res.message
    ids = {h["id"] for h in res.payload["holes"]}
    assert ids == {"FXDH2601", "FXDH2602"}
    assert res.payload["dataset"]["hole_filter"] == "FXDH2601,FXDH2602"
    none = run(alpha(), syn.ALPHA_URL, holes=["NOPE*"])
    assert none.status == "NO_MODEL" and none.error_code == "NO_HOLES_MATCH_FILTER"
    assert none.payload is None and none.payload_gz is None


def test_failures_are_reported_not_raised():
    bad = run(alpha(), "https://example.com/not-a-drive-link")
    assert bad.status == "FAILED" and bad.error_code == "INVALID_URL"
    empty = run(InMemoryConnector("1EmptyFolder0000000000000000000", "Empty", {}),
                "https://drive.google.com/drive/folders/1EmptyFolder0000000000000000000")
    assert empty.status == "FAILED" and empty.error_code == "EMPTY_SOURCE"


def test_counts_contain_no_values_or_identifiers(alpha_result):
    c = alpha_result.counts()
    text = repr(c)
    assert c["status"] == "MODEL_READY" and c["readings_valid"] == 179
    for forbidden in ("FXDH", "Alpha North", syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, "Easting"):
        assert forbidden not in text
