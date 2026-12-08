"""Depth validation, QC separation, export duplicates vs true repeats, units, LOD."""

from __future__ import annotations

import pandas as pd
import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.engine import sanitize_mapping
from tests.conftest import run
from tests.fixtures import synthetic as syn


def readings(result):
    return result.table("pxrf_3d_coordinates")


def long_values(result):
    return result.table("pxrf")


def by_sample(df, sample):
    return df[df["Sample_ID"] == sample]


# ------------------------------------------------------------------ depth validation
def test_depth_beyond_eoh_excluded_without_position(alpha_result):
    r = by_sample(readings(alpha_result), "FXDH2602_45").iloc[0]
    assert r["Validation_Status"] == "EXCLUDED" and r["Exclusion_Reason"] == "DEPTH_GT_EOH"
    assert pd.isna(r["Elevation"]) and r["Coordinate_Mode"] == "NONE"  # no extrapolated position


def test_negative_depth_excluded(alpha_result):
    r = by_sample(readings(alpha_result), "FXDH2605-A").iloc[0]
    assert r["Exclusion_Reason"] == "NEGATIVE_DEPTH" and pd.isna(r["Elevation"])


def test_unknown_depth_excluded_not_guessed(alpha_result):
    r = by_sample(readings(alpha_result), "FXDH2603").iloc[0]
    assert r["Exclusion_Reason"] == "UNKNOWN_DEPTH" and pd.isna(r["Depth_m"])


def test_depth_column_used_for_generic_file(alpha_result):
    r = by_sample(readings(alpha_result), "FXDH2605-B").iloc[0]
    assert r["Depth_m"] == 44.5 and r["Validation_Status"] == "VALID"


def test_interval_midpoint_depth(beta_result):
    r = readings(beta_result)
    row = r[(r["Hole_ID"] == "BRC001") & (r["Depth_From"] == 10)].iloc[0]
    assert row["Depth_To"] == 11 and row["Depth_m"] == pytest.approx(10.5)


def test_file_name_depth_range_is_only_a_warning(alpha_result):
    q = alpha_result.qaqc_report
    warn = [i for i in q["issues"] if i["code"] == "DEPTH_OUTSIDE_FILE_NAME_RANGE"]
    assert len(warn) == 1 and warn[0]["count"] == 1 and "FXDH2602" in warn[0]["source"]


# ------------------------------------------------------------------ hole identification
def test_incorrect_hole_id_excluded_not_reassigned(alpha_result):
    r = by_sample(readings(alpha_result), "FXHD2605_12").iloc[0]
    assert r["Exclusion_Reason"] == "INCORRECT_HOLE_ID"
    assert pd.isna(r["Hole_ID"]) and r["Hole_Candidate"] == "FXHD2605"


def test_hole_from_sample_id_beats_file_name(alpha_result):
    r = readings(alpha_result)
    checks = r[r["Source_File_Name"].str.contains("CHECK_FXDH2601") & r["Sample_ID"].str.startswith("FXDH2601")]
    assert len(checks) == 4 and set(checks["Hole_ID"]) == {"FXDH2601"}


def test_ambiguous_file_name_hole():
    collar = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
              ["ZZDH0001", 600000, 5100000, 1200, 0, -90, 50], ["ZZDH0002", 600100, 5100000, 1200, 0, -90, 50]]
    px = [["Sample", "Depth (m)", "Fe ppm", "Cu ppm"], ["S1", 5, 50000, 100], ["S2", 6, 51000, 110]]
    con = InMemoryConnector("1AmbiguousFolder00000000000000", "Ambiguity Test",
                            {"collar.csv": syn.csv_bytes(collar), "ZZDH0001_ZZDH0002_pXRF.csv": syn.csv_bytes(px)})
    res = run(con, "https://drive.google.com/drive/folders/1AmbiguousFolder00000000000000")
    # nothing can be placed, so there is no model - the hole is never guessed; the person is asked
    # to confirm the columns in the schema mapping instead
    assert res.status == "NEEDS_MAPPING" and res.payload is None, res.message
    item = next(i for i in res.schema["items"] if i["type"] == "table")
    assert item["reason"] == "unplaced_readings" and item["file"] == "ZZDH0001_ZZDH0002_pXRF.csv"
    r = res.table("pxrf_3d_coordinates")
    assert set(r["Exclusion_Reason"]) == {"HOLE_AMBIGUOUS"}
    assert r["Hole_ID"].isna().all()


# ------------------------------------------------------------------ QC samples
@pytest.mark.parametrize("sample,flag", [("OREAS 45e", "CRM"), ("BLANK SiO2", "BLANK"),
                                         ("CAL CHECK 316", "CALIBRATION")])
def test_qc_samples_separated(alpha_result, sample, flag):
    r = by_sample(readings(alpha_result), sample).iloc[0]
    assert r["QC_Flag"] == flag and r["Validation_Status"] == "QC"
    v = long_values(alpha_result)
    assert (v[v["Sample_ID"] == sample]["Validation_Status"] == f"QC_{flag}").all()


def test_qc_not_in_statistics(alpha_result):
    stats = alpha_result.table("pxrf_statistics")
    fe = stats[(stats["Element"] == "Fe") & (stats["Group_Type"] == "ALL")].iloc[0]
    v = long_values(alpha_result)
    expected = v[(v["Element"] == "Fe") & v["Validation_Status"].isin(["VALID", "RELATIVE_ONLY"])]
    assert fe["Valid_Count"] == len(expected)


# ------------------------------------------------------------------ duplicates vs repeats
def test_export_duplicates_removed_once(alpha_result):
    # v4.5 default: the equivalent .csv / Google Sheet exports are not read at all (one copy)
    r = readings(alpha_result)
    assert (r["Hole_ID"] == "FXDH2602").sum() == 41
    assert len(alpha_result.table("pxrf_duplicates")) == 0
    # when every equivalent export is read on request, reading-level dedupe still keeps one copy
    from ngm3d.connectors import InMemoryConnector
    from tests.conftest import run
    from tests.fixtures import synthetic as syn

    allx = run(InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files()), syn.ALPHA_URL,
               datasets=["actual", "equivalent_exports"])
    r = readings(allx)
    assert (r["Hole_ID"] == "FXDH2602").sum() == 41  # one copy kept from xlsx/csv/Google Sheet
    d = allx.table("pxrf_duplicates")
    assert len(d) == 82 and d["Duplicate_Of"].notna().all()
    kept = set(r["Reading_UID"])
    assert set(d["Duplicate_Of"]) <= kept and not (set(d["Reading_UID"]) & kept)
    assert allx.summary["repeat_readings"] == alpha_result.summary["repeat_readings"] == 22  # repeats kept


def test_true_repeats_kept_and_flagged(alpha_result):
    r = readings(alpha_result)
    rep = by_sample(r, "FXDH2603_10")
    assert len(rep) == 2 and set(rep["Repeat_Flag"]) == {"REPEAT"}
    assert rep["Repeat_Group"].nunique() == 1


def test_multi_instrument_repeats(alpha_result):
    r = readings(alpha_result)
    mi = r[r["Repeat_Flag"] == "REPEAT_MULTI_INSTRUMENT"]
    assert set(mi["Instrument_Profile"]) == {"vanta", "bruker"}
    assert len(mi) == 20


def test_repeat_with_identical_values_in_one_file_not_removed():
    collar = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
              ["ZZDH0003", 600000, 5100000, 1200, 0, -90, 50]]
    px = [["Reading No", "Sample", "Depth (m)", "Fe ppm", "Cu ppm"],
          [1, "ZZDH0003_5", 5, 50000, 100], [2, "ZZDH0003_5", 5, 50000, 100]]
    con = InMemoryConnector("1RepeatFolder000000000000000000", "Repeat Test",
                            {"collar.csv": syn.csv_bytes(collar), "ZZDH0003/pxrf.csv": syn.csv_bytes(px)})
    res = run(con, "https://drive.google.com/drive/folders/1RepeatFolder000000000000000000")
    assert res.status == "MODEL_READY", res.message
    r = res.table("pxrf_3d_coordinates")
    # different measurement numbers in the same export = two real measurements
    assert len(r) == 2 and set(r["Repeat_Flag"]) == {"REPEAT"}


# ------------------------------------------------------------------ units & LOD
def test_percent_converted_to_ppm(beta_result):
    v = long_values(beta_result)
    fe = v[(v["Element"] == "Fe") & (v["Original_Unit"] == "percent")]
    assert len(fe) > 0
    ok = fe[fe["Validation_Status"] == "VALID"]
    assert ((ok["Normalized_Value_ppm"] - ok["Original_Value"].astype(float) * 10_000).abs() < 1e-6).all()


def test_ppm_unchanged(beta_result):
    v = long_values(beta_result)
    cu = v[(v["Element"] == "Cu") & (v["Validation_Status"] == "VALID")]
    assert (cu["Original_Unit"] == "ppm").all()
    assert ((cu["Normalized_Value_ppm"] - cu["Original_Value"].astype(float)).abs() < 1e-9).all()


def test_lod_values_kept_as_lod(beta_result):
    v = long_values(beta_result)
    mo = v[(v["Element"] == "Mo") & (v["Validation_Status"] == "BELOW_LOD")]
    assert len(mo) > 0
    assert mo["Normalized_Value_ppm"].isna().all()  # never 0
    assert (mo["Detection_Limit"] == 5).all() and (mo["LOD_Flag"] == "BELOW_LOD").all()


def test_lod_tokens_in_vanta_export(alpha_result):
    v = long_values(alpha_result)
    lod = v[v["Validation_Status"] == "BELOW_LOD"]
    assert set(lod["Element"]) <= {"As", "Mo", "Pb"}
    assert lod["Normalized_Value_ppm"].isna().all()


def test_unknown_units_not_converted_or_mixed(alpha_result):
    v = long_values(alpha_result)
    bruker = v[v["Instrument"].str.contains("Bruker")]
    assert len(bruker) == 40
    assert (bruker["Original_Unit"] == "UNKNOWN").all()
    assert (bruker["Validation_Status"] == "UNIT_UNKNOWN").all()
    assert bruker["Normalized_Value_ppm"].isna().all()
    stats = alpha_result.table("pxrf_statistics")
    by_inst = stats[(stats["Group_Type"] == "INSTRUMENT") & (stats["Group"] == "bruker")]
    assert len(by_inst) == 4 and (by_inst["Valid_Count"] == 0).all()
    assert (by_inst["Unit_Unknown_Count"] == 10).all()
    # magnitude comparison is offered as a hint for the user to confirm, never applied
    hints = alpha_result.qaqc_report["unit_hints"]
    fe = [h for h in hints if h["element"] == "Fe"]
    assert fe and fe[0]["suggested_unit_to_confirm"] == "percent"


def test_unit_override_applies():
    """After the user confirms the Bruker unit in the schema mapping, values are converted -
    for this session's request only (nothing is written)."""
    con = InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files())
    first = run(con, syn.ALPHA_URL)
    assert first.ok and any(i["type"] == "unit" and i["blocking"] for i in first.schema["items"])
    mapping = sanitize_mapping({"units": [
        {"file": "*Bruker*", "elements": ["Fe", "Ca"], "unit": "percent"},
        {"file": "*Bruker*", "elements": ["Cu", "Zn"], "unit": "ppm"}]}, confirmed_by="test-user")
    assert all(u["confirmed_by"] == "test-user" for u in mapping["units"])
    res = run(con, syn.ALPHA_URL, mapping=mapping)
    assert res.status == "MODEL_READY", res.message
    v = res.table("pxrf")
    b = v[v["Instrument"].str.contains("Bruker")]
    assert (b["Validation_Status"] != "UNIT_UNKNOWN").all()
    fe = b[b["Element"] == "Fe"]
    assert (fe["Original_Unit"] == "percent").all() and (fe["Normalized_Value_ppm"] > 10_000).all()
    assert not any(i["type"] == "unit" for i in res.schema["items"])
    assert res.manifest["fingerprint"] != first.manifest["fingerprint"]  # mapping is part of the request


def test_unconfirmed_mapping_values_rejected():
    m = sanitize_mapping({"units": [{"file": "*", "elements": ["Fe"], "unit": "furlongs"}],
                          "kinds": [{"file": "a.csv", "kind": "nonsense"}],
                          "dip_convention": "sideways", "evil": 1, "confirmed_by": "someone else"}, confirmed_by="u")
    assert m == {}
    for bad in ({"epsg": "abc"}, {"epsg": 12}):
        with pytest.raises(ValueError):
            sanitize_mapping({"crs": bad}, confirmed_by="u")
    with pytest.raises(ValueError):
        sanitize_mapping(["not", "an", "object"], confirmed_by="u")
