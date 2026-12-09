"""v4.5 drilling source selection, pXRF classification, integrated tables and Continue processing.

SYNTHETIC data only (generated in memory). The fixture mimics a drilling folder that mixes the
latest field year with an earlier year, planning, processing / QA-QC products, a historical
compilation, a file marked as old, a geology log and a sampling sheet with element columns, a
per-hole collar survey next to the collar register, and an integrated pXRF table."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ngm3d import engine
from ngm3d.connectors import InMemoryConnector
from ngm3d.engine import ProcessRequest, StageClock, continue_update, files_waiting, process
from tests.fixtures import synthetic as syn

GAMMA_ID = "1FixtureGammaFolder00000000000"
GAMMA_URL = f"https://drive.google.com/drive/folders/{GAMMA_ID}"
GAMMA_NAME = "Gamma Fixture Drilling"
CRS_ROWS = [["Coordinate system: WGS 84 / UTM zone 48N"], ["SYNTHETIC FIXTURE - not real data"], []]
HDR = ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]
HOLES = {  # actual 2026 field holes
    "GXDH2601": (600100.0, 5100200.0, 1250.0, 45.0, -60.0, 40.0),
    "GXDH2602": (600300.0, 5100150.0, 1248.5, 90.0, -70.0, 40.0),
    "GXDH2603": (600250.0, 5100400.0, 1255.0, 0.0, -90.0, 30.0),
}
EARLIER = {"GXDH2501": (600900.0, 5100900.0, 1270.0, 0.0, -60.0, 30.0)}
HISTORIC = {"HGX001": (601500.0, 5101500.0, 1280.0, 0.0, -90.0, 60.0),
            "HGX002": (601600.0, 5101500.0, 1281.0, 0.0, -90.0, 60.0)}
PLANNED = {"GXDH2690": (602000.0, 5102000.0, 1290.0, 0.0, -60.0, 100.0),
           "GXDH2691": (602100.0, 5102000.0, 1291.0, 0.0, -60.0, 100.0)}


def _collar(holes: dict) -> list[list]:
    return CRS_ROWS + [HDR] + [[h, *v] for h, v in holes.items()]


def _pxrf_rows() -> dict[str, list[list]]:
    rng = np.random.RandomState(2690)
    return {h: syn.vanta_rows(h, range(1, 21), rng, start_index=100 * (i + 1)) for i, h in enumerate(HOLES)}


def gamma_files(integrated: str | None = None) -> dict[str, bytes]:
    """integrated: None | "complete" | "incomplete" (one reading of GXDH2602 missing)."""
    x = syn.xlsx
    px = _pxrf_rows()
    files: dict[str, bytes] = {
        "2026/Collar/GX_Collar_Register.xlsx": x({"Collar": _collar(HOLES)}),
        # measured per-hole collar survey disagreeing with the register (register wins)
        "2026/GXDH2601/Collar Survey/GXDH2601_collar_survey.xlsx": x(
            {"Collar": _collar({"GXDH2601": (600105.0, 5100200.0, 1250.0, 45.0, -60.0, 40.0)})}),
        "2026/Survey/GX_Downhole_Survey.xlsx": x({"Survey": [["HoleID", "Depth", "Azimuth", "Dip"],
                                                             ["GXDH2601", 0, 45, -60], ["GXDH2601", 30, 47, -58],
                                                             ["GXDH2602", 0, 90, -70], ["GXDH2602", 30, 92, -69]]}),
        "2025/Collar/GX_Collar_2025.xlsx": x({"Collar": _collar(EARLIER)}),
        "2025/GXDH2501/pXRF/GXDH2501_pXRF.xlsx": x({"Results": syn.vanta_rows(
            "GXDH2501", range(1, 11), np.random.RandomState(1), start_index=900)}),
        "Planning/GX_Planned_Collars.xlsx": x({"Collar": _collar(PLANNED)}),
        "Planning/GX_Planned_Survey.xlsx": x({"Survey": [["HoleID", "Depth", "Azimuth", "Dip"],
                                                        ["GXDH2690", 0, 0, -60], ["GXDH2690", 100, 0, -60]]}),
        "Historical Data/GX_Historical_Collars.xlsx": x({"Collar": _collar(HISTORIC)}),
        "2026/Processing/GX_pXRF_QAQC_summary.xlsx": x({"Results": syn.vanta_rows(
            "GXDH2601", range(1, 5), np.random.RandomState(3), start_index=950)}),
        # a superseded copy: flagged for review, never imported (its readings are different)
        "2026/GXDH2601/pXRF/GXDH2601_pXRF_old.xlsx": x({"Results": syn.vanta_rows(
            "GXDH2601", range(1, 6), np.random.RandomState(4), start_index=990)}),
        # element columns but no pXRF evidence: a geology log and a sampling sheet awaiting results
        "2026/GXDH2602/Geology/GXDH2602_Geology_Log.xlsx": x({"Log": [
            ["Hole", "From", "To", "Lithology", "Fe", "Cu"],
            ["GXDH2602", 0, 10, "Andesite", 5.1, 120], ["GXDH2602", 10, 40, "Diorite", 4.2, 90]]}),
        "2026/GXDH2603/Sampling/GXDH2603_Sampling_Sheet.xlsx": x({"Samples": [
            ["Hole", "Sample", "From", "To", "Fe", "Cu", "Zn"],
            ["GXDH2603", "S001", 0, 2, None, None, None], ["GXDH2603", "S002", 2, 4, None, None, None]]}),
    }
    for h, rows in px.items():
        # an extra chart sheet and a notes sheet: skipped without reading their cells as tables
        files[f"2026/{h}/pXRF/{h}_pXRF.xlsx"] = x({"Results": rows, "Chart": [["Cu chart"]],
                                                   "Notes": [["operator notes"], ["battery swapped"]]})
    if integrated:
        body = [r for h in HOLES for r in px[h][1:]]
        if integrated == "incomplete":
            body = [r for r in body if r[5] != "GXDH2602_7"]
        files["2026/pXRF/GX_pXRF_Integrated_All_Holes.xlsx"] = x({"Results": [px["GXDH2601"][0]] + body})
    return files


def gamma(integrated: str | None = None) -> InMemoryConnector:
    return InMemoryConnector(GAMMA_ID, GAMMA_NAME, gamma_files(integrated))


def run(con=None, retain: bool = False, **kw):
    res = process(con or gamma(), ProcessRequest(source_url=GAMMA_URL, **kw), retain=retain)
    assert res.ok, res.message
    return res


def reports(res) -> dict[str, dict]:
    return {r["path"].split("/")[-1]: r for r in res.manifest["discovery"]}


def audit(res) -> pd.DataFrame:
    return pd.DataFrame(res.audit).set_index("Hole_ID")


@pytest.fixture(scope="module")
def default_result():
    return run()


def readings(res) -> dict[str, int]:
    return res.table("pxrf_3d_coordinates").groupby("Hole_ID").size().to_dict()


EXPECTED = {"GXDH2601": 20, "GXDH2602": 20, "GXDH2603": 20}


# ----------------------------------------------------------------------------- datasets
def test_default_is_actual_field_data_of_latest_year(default_result):
    p = default_result.discovery["provenance"]
    assert p["latest_year"] == 2026 and p["years"] == [2025, 2026]  # derived from folders, not configured
    assert p["selected_datasets"] == ["actual"]
    assert p["files_by_dataset"] == {"actual": 8, "actual_earlier": 2, "planned": 2, "historical": 1,
                                     "derived": 1, "review": 1}
    assert readings(default_result) == EXPECTED
    steps = {s["key"]: s for s in default_result.discovery["steps"]}
    assert steps["datasets"]["count"] == 8 and "2026" in steps["datasets"]["detail"]


def test_other_datasets_are_listed_not_read(default_result):
    rep = reports(default_result)
    for name, ds in (("GX_Collar_2025.xlsx", "actual_earlier"), ("GXDH2501_pXRF.xlsx", "actual_earlier"),
                     ("GX_Historical_Collars.xlsx", "historical"), ("GX_pXRF_QAQC_summary.xlsx", "derived"),
                     ("GX_Planned_Survey.xlsx", "planned")):
        assert rep[name]["status"] == "NOT_SELECTED_DATASET" and rep[name]["dataset"] == ds and rep[name]["reason"]
        assert rep[name]["tables"] == []


def test_files_marked_old_are_flagged_for_review_never_imported(default_result):
    rep = reports(default_result)["GXDH2601_pXRF_old.xlsx"]
    assert rep["status"] == "REVIEW_FLAGGED" and rep["dataset"] == "review"
    r = default_result.table("pxrf_3d_coordinates")
    assert not r["Source_File_Name"].str.endswith("GXDH2601_pXRF_old.xlsx").any()


def test_planned_holes_are_never_measured_drilling(default_result):
    a = audit(default_result)
    for h in PLANNED:
        assert a.loc[h, "Hole_Class"] == "PLANNED" and a.loc[h, "Exclusion_Reason"] == "planned_hole_only"
        assert not a.loc[h, "Included_Absolute_3D"]
    # the planned collar table is read for hole IDs only; the planned survey is not read at all
    rep = reports(default_result)
    assert [t["kind"] for t in rep["GX_Planned_Collars.xlsx"]["tables"]] == ["collar_planned"]
    assert "hole IDs only" in rep["GX_Planned_Collars.xlsx"]["reason"]
    assert set(default_result.table("collar")["Hole_ID"]) == set(HOLES)
    assert not set(default_result.table("survey")["Hole_ID"]) & set(PLANNED)


def test_earlier_year_and_historical_holes_are_separate(default_result):
    a = audit(default_result)
    assert a.loc["GXDH2501", "Hole_Class"] == "HISTORICAL"
    assert a.loc["GXDH2501", "Exclusion_Reason"] == "other_dataset_only"
    s = default_result.summary
    assert (s["holes_verified_drilled"], s["holes_planned"], s["holes_historical"]) == (3, 2, 1)
    assert s["holes_absolute_3d"] == 3
    # selected on request, with their provenance kept
    res = run(datasets=["actual", "historical", "actual_earlier"])
    a = audit(res)
    assert {h: a.loc[h, "Hole_Class"] for h in ("HGX001", "HGX002", "GXDH2501")} == \
        {"HGX001": "HISTORICAL", "HGX002": "HISTORICAL", "GXDH2501": "HISTORICAL"}
    assert all(a.loc[h, "Hole_Class"] == "VERIFIED_DRILLED" for h in HOLES)
    assert readings(res)["GXDH2501"] == 10


def test_unknown_dataset_names_fall_back_to_actual():
    res = run(datasets=["no_such_dataset"])
    assert res.discovery["provenance"]["selected_datasets"] == ["actual"] and readings(res) == EXPECTED


# ----------------------------------------------------------------------------- pXRF false positives
def test_geology_log_and_sampling_sheet_are_not_pxrf(default_result):
    rep = reports(default_result)
    log = rep["GXDH2602_Geology_Log.xlsx"]["tables"][0]
    assert log["kind"] == "geology" and log["not_pxrf"] == "geology_log_without_pxrf_evidence"
    smp = rep["GXDH2603_Sampling_Sheet.xlsx"]["tables"][0]
    assert smp["kind"] != "pxrf" and smp["not_pxrf"] == "no_measurement_values"
    r = default_result.table("pxrf_3d_coordinates")
    assert set(r["Source_File_Name"]) == {f"2026/{h}/pXRF/{h}_pXRF.xlsx" for h in HOLES}


def test_planned_survey_table_is_not_an_actual_survey():
    from ngm3d.discovery.classify import classify_table
    from ngm3d.discovery.tables import locate_table
    from ngm3d.models import SourceFile

    rows = [["HoleID", "Depth", "Azimuth", "Dip"], ["GXDH2690", 0, 0, -60], ["GXDH2690", 100, 0, -60]]
    sf = SourceFile("f1", "GX_Planned_Survey.xlsx", "Design", "application/vnd.ms-excel")
    t = locate_table(sf, "Survey", rows)
    assert classify_table(t) == "survey_planned"


# ----------------------------------------------------------------------------- collars
def test_collar_register_wins_over_measured_collar_survey(default_result):
    c = default_result.table("collar").set_index("Hole_ID")
    assert c.loc["GXDH2601", "Easting"] == pytest.approx(600100.0)  # the register's value
    assert c.loc["GXDH2601", "Source_File_Name"] == "2026/Collar/GX_Collar_Register.xlsx"
    a = audit(default_result)
    assert "conflict: Easting" in a.loc["GXDH2601", "Duplicate_ID"]
    assert default_result.summary["holes_duplicate_ids"] == 1


# ----------------------------------------------------------------------------- integrated tables
def test_validated_integrated_table_replaces_covered_raw_files():
    res = run(gamma("complete"))
    info = res.discovery["provenance"]["integrated"]
    assert info["status"] == "VALIDATED" and info["holes_covered"] == 3
    assert info["readings_checked"] == info["readings_found"] == 40 and info["covered_files"] == 1
    rep = reports(res)
    covered = [n for n, r in rep.items() if r["status"] == "COVERED_BY_INTEGRATED"]
    assert covered == ["GXDH2603_pXRF.xlsx"] and "not read again" in rep[covered[0]]["reason"]
    assert readings(res) == EXPECTED  # nothing lost; sampled originals are equivalent readings


def test_incomplete_integrated_table_reads_every_original():
    res = run(gamma("incomplete"))
    info = res.discovery["provenance"]["integrated"]
    assert info["status"] == "NOT_VALIDATED" and info["readings_found"] == info["readings_checked"] - 1
    rep = reports(res)
    assert not [n for n, r in rep.items() if r["status"] == "COVERED_BY_INTEGRATED"]
    assert readings(res) == EXPECTED  # the reading missing from the integrated table is kept


def test_raw_files_option_disables_the_integrated_shortcut():
    res = run(gamma("complete"), datasets=["actual", "raw_files"])
    assert res.discovery["provenance"]["integrated"] is None
    assert reports(res)["GXDH2603_pXRF.xlsx"]["status"] == "PARSED" and readings(res) == EXPECTED


# ----------------------------------------------------------------------------- stage B
def test_stage_b_breakdown_and_skipped_sheets(default_result):
    b = next(s for s in default_result.diagnostic["stages"] if s["key"] == "B")
    assert {"download", "open_workbook", "sheet_rows", "header_detection", "classification", "normalisation",
            "coordinates", "qaqc_dedupe", "serialisation"} <= set(b["breakdown_s"])
    assert all(v >= 0 for v in b["breakdown_s"].values())
    rep = reports(default_result)["GXDH2601_pXRF.xlsx"]
    assert [s["sheet"] for s in rep["skipped_sheets"]] == ["Chart"]
    assert [t["sheet"] for t in rep["tables"]] == ["Results"]


def _stop_after(monkeypatch, n_files: int):
    calls = {"n": 0}
    real = StageClock.expired

    def expired(self):
        if self.stage == "read_tables":
            calls["n"] += 1
            return calls["n"] > n_files
        return real(self)
    monkeypatch.setattr(StageClock, "expired", expired)


def _record_fetches(con: InMemoryConnector) -> list[str]:
    seen: list[str] = []
    real = con.fetch

    def fetch(sf):
        seen.append(sf.full_path)
        return real(sf)
    con.fetch = fetch
    return seen


@pytest.mark.parametrize("n_read", [7, 2])
def test_continue_processing_reads_only_unread_files(monkeypatch, n_read):
    # 7: a partial model exists; 2: only collar tables were read - no model yet (READ_INCOMPLETE,
    # never "no pXRF table recognised" or a schema question)
    con = gamma()
    seen = _record_fetches(con)
    _stop_after(monkeypatch, n_read)
    first = process(con, ProcessRequest(source_url=GAMMA_URL), retain=True)
    waiting = files_waiting(first.retained)
    assert waiting > 0 and first.summary["files_not_read_time_budget"] == waiting
    if first.ok:
        assert "B" in first.summary["incomplete_stages"] and first.summary["run_status"] == "PARTIAL_SUCCESS"
    else:
        assert first.error_code == "READ_INCOMPLETE" and "Continue processing" in first.message
    read_first = list(seen)
    assert len(read_first) == n_read
    monkeypatch.undo()
    seen.clear()
    res = continue_update(con, first.retained)
    assert res.ok, res.message
    assert len(seen) == waiting and not set(seen) & set(read_first)  # no file read twice
    assert files_waiting(res.retained) == 0 and "B" not in res.summary["incomplete_stages"]
    assert readings(res) == EXPECTED
    assert set(res.table("collar")["Hole_ID"]) == set(HOLES)
    assert res.summary["holes_absolute_3d"] == 3


def test_continue_with_nothing_waiting_is_refused():
    first = run(retain=True)
    assert files_waiting(first.retained) == 0
    res = continue_update(gamma(), first.retained)
    assert not res.ok and res.error_code == "NOTHING_TO_CONTINUE"


def test_parser_objects_released_after_normalisation_and_terrain_read_before_pxrf(monkeypatch):
    # v5.2: the terrain is read right after the collars - before any pXRF table is in memory; the raw table grids
    # are dropped and memory released right after normalisation
    order: list[str] = []
    real_light, real_release = engine._light_disc, engine.release_memory

    def light(d):
        out = real_light(d)
        order.append("light" if all(len(t.frame) == 0 for t in out.tables) else "not-light")
        return out
    monkeypatch.setattr(engine, "_light_disc", light)
    monkeypatch.setattr(engine, "release_memory", lambda: (order.append("release"), real_release())[1])
    monkeypatch.setattr(engine, "build_terrain", lambda *a, **k: (order.append("terrain"),
                                                                 engine.TerrainResult(status="NOT_FOUND"))[1])
    run()
    assert "not-light" not in order and "light" in order
    i = order.index("light")
    assert order[i + 1] == "release"
    if "terrain" in order:
        assert order.index("terrain") < i  # before the pXRF tables were read and normalised


# ----------------------------------------------------------------------------- server flow
from tests.test_server import DEMO, Browser, start  # noqa: E402,F401  (start: server fixture)


def test_server_continue_after_read_stage_stopped_before_a_model(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    b = Browser(base)
    _stop_after(monkeypatch, 2)
    code, r = b.post("/api/process", {"source_url": GAMMA_URL})
    assert not r["ok"] and r["error_code"] == "READ_INCOMPLETE" and r["files_waiting"] == 7
    assert "schema" not in r["message"].lower()
    sess = b.json("/api/session")[1]
    assert sess["pending_files_waiting"] == 7 and sess["model"] is None
    monkeypatch.undo()
    code, r = b.post("/api/continue")
    assert code == 200 and r["ok"], r.get("message")
    assert r["model"]["files_waiting"] == 0 and r["model"]["summary"]["holes_absolute_3d"] == 3
    assert b.json("/api/session")[1]["pending_files_waiting"] == 0
    code, r = b.post("/api/continue")
    assert code == 409 and r["error_code"] == "NOTHING_TO_CONTINUE"


def test_server_continue_completes_a_partial_model(start, monkeypatch):
    _, base = start(DEMO, connector_factory=lambda s: gamma())
    b = Browser(base)
    code, r = b.post("/api/continue")
    assert code == 409 and r["error_code"] == "NOTHING_LOADED"
    _stop_after(monkeypatch, 7)
    code, r = b.post("/api/process", {"source_url": GAMMA_URL})
    assert code == 200 and r["ok"] and r["model"]["files_waiting"] == 2
    monkeypatch.undo()
    code, r = b.post("/api/continue")
    assert code == 200 and r["ok"] and r["model"]["files_waiting"] == 0
    assert r["model"]["summary"]["run_status"] in ("SUCCESS", "PARTIAL_SUCCESS")
    assert "B" not in r["model"]["summary"]["incomplete_stages"]
