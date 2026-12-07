"""Collar parsing, coordinate calculation (straight + minimum curvature), missing
elevation and CRS handling."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from ngm3d.connectors import InMemoryConnector
from ngm3d.discovery import discover
from ngm3d.normalization import Overrides, detect_crs, normalize_collars
from ngm3d.trajectory import build_trajectories, detect_dip_convention
from ngm3d.trajectory.geometry import MinimumCurvature, straight_offsets, unit_vector
from tests.fixtures import synthetic as syn

FOLDER = "1CollarTestFolder0000000000000"
URL = f"https://drive.google.com/drive/folders/{FOLDER}"


def collars_from(files: dict[str, bytes], ov: Overrides | None = None):
    con = InMemoryConnector(FOLDER, "Collar test", files)
    disc = discover(con.list_files(con.resolve(URL)), con.fetch)
    return normalize_collars(disc.by_kind("collar"), ov or Overrides())


# ------------------------------------------------------------------ collar parsing
def test_collar_cyrillic_decimal_comma_and_xy_swap(beta_result):
    res = beta_result
    c = res.table("collar").set_index("Hole_ID")
    # X column held northings and Y eastings (survey convention): swapped by magnitude, reported
    assert c.loc["BRC001", "Easting"] == pytest.approx(412345.2)
    assert c.loc["BRC001", "Northing"] == pytest.approx(5012345.6)
    assert c.loc["BRC001", "Elevation"] == pytest.approx(980.4)
    assert (c["XY_Check"] == "SWAPPED_BY_MAGNITUDE").all()
    assert c.loc["BRC004", "Total_Depth"] == 100.0
    assert c.loc["BRC001", "Hole_ID_Source"] == "BRC-001"  # original spelling kept for traceability


def test_collar_labelled_columns_verified(alpha_result):
    res = alpha_result
    c = res.table("collar")
    assert len(c) == 6  # planned-hole sheet ignored
    assert "FXDH2701" not in set(c["Hole_ID"])
    assert set(c["XY_Check"]) == {"VERIFIED_LABEL_AND_MAGNITUDE"}
    assert c["Source_File_Name"].eq("FXA_COLLAR.xlsx").all() and c["Source_Row"].notna().all()


def test_zero_coordinates_are_invalid_not_used():
    rows = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
            ["ZZDH0001", 600000, 5100000, 1200, 0, -60, 50],
            ["ZZDH0002", 0, 0, 0, 0, -60, 50]]
    collars, issues = collars_from({"collar.csv": syn.csv_bytes(rows)})
    bad = collars.set_index("Hole_ID").loc["ZZDH0002"]
    assert math.isnan(bad["Easting"]) and math.isnan(bad["Northing"])
    assert any(i.code == "INVALID_COORDINATES" and i.hole_id == "ZZDH0002" for i in issues)


def test_duplicate_collars_conflict_reported():
    rows = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
            ["ZZDH0001", 600000, 5100000, 1200, 0, -60, 50]]
    rows2 = [["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"],
             ["ZZDH0001", 600050, 5100000, 1200, 0, -60, 50]]
    collars, issues = collars_from({"a/collar_a.csv": syn.csv_bytes(rows), "b/collar_b.csv": syn.csv_bytes(rows2)})
    assert len(collars) == 1
    assert any(i.code == "COLLAR_CONFLICT" for i in issues)


# ------------------------------------------------------------------ geometry
def test_unit_vector_conventions():
    np.testing.assert_allclose(unit_vector(0, 90), [0, 0, -1], atol=1e-12)  # vertical down
    np.testing.assert_allclose(unit_vector(90, 0), [1, 0, 0], atol=1e-12)  # horizontal east
    np.testing.assert_allclose(unit_vector(0, 0), [0, 1, 0], atol=1e-12)  # horizontal north


def test_straight_hole_formula():
    # spec 12.1: E = E0 + d cos(dip) sin(az); N = N0 + d cos(dip) cos(az); Z = Z0 - d sin(dip)
    off = straight_offsets(45.0, 60.0, [10.0])[0]
    assert off[0] == pytest.approx(10 * math.cos(math.radians(60)) * math.sin(math.radians(45)))
    assert off[1] == pytest.approx(10 * math.cos(math.radians(60)) * math.cos(math.radians(45)))
    assert off[2] == pytest.approx(-10 * math.sin(math.radians(60)))


def test_minimum_curvature_quarter_circle_exact():
    r = 100.0
    mc = MinimumCurvature([0.0, math.pi / 2 * r], [90.0, 90.0], [90.0, 0.0])  # down -> east over a 90 deg arc
    end = mc.offsets([math.pi / 2 * r])[0]
    np.testing.assert_allclose(end, [r, 0.0, -r], atol=1e-9)
    mid = mc.offsets([math.pi / 4 * r])[0]  # exact point on the arc, not a chord interpolation
    np.testing.assert_allclose(mid, [r * (1 - math.cos(math.pi / 4)), 0.0, -r * math.sin(math.pi / 4)], atol=1e-9)


def test_minimum_curvature_constant_orientation_equals_straight():
    mc = MinimumCurvature([0, 50, 100], [30, 30, 30], [70, 70, 70])
    np.testing.assert_allclose(mc.offsets([25.0, 80.0, 120.0]), straight_offsets(30, 70, [25.0, 80.0, 120.0]),
                               atol=1e-9)


def test_reading_coordinates_straight_assumed(alpha_result):
    res = alpha_result
    r = res.table("pxrf_3d_coordinates")
    row = r[(r["Sample_ID"] == "FXDH2601_10") & (r["Instrument_Profile"] == "vanta")].iloc[0]
    e0, n0, z0, az, dip, _ = syn.ALPHA_HOLES["FXDH2601"]
    assert row["Trajectory_Method"] == "STRAIGHT_ASSUMED"  # never reported as surveyed
    assert row["Easting"] == pytest.approx(e0 + 10 * math.cos(math.radians(60)) * math.sin(math.radians(az)))
    assert row["Northing"] == pytest.approx(n0 + 10 * math.cos(math.radians(60)) * math.cos(math.radians(az)))
    assert row["Elevation"] == pytest.approx(z0 - 10 * math.sin(math.radians(60)))


def test_reading_coordinates_from_survey(beta_result):
    res = beta_result
    r = res.table("pxrf_3d_coordinates")
    methods = r.groupby("Hole_ID")["Trajectory_Method"].first().to_dict()
    assert methods["BRC001"] == "SURVEY_MINIMUM_CURVATURE"
    assert methods["BRC002"] == "SURVEY_MINIMUM_CURVATURE"
    assert methods["BRC004"] == "SURVEY_MINIMUM_CURVATURE"
    assert methods["BRC003"] == "STRAIGHT_ASSUMED"  # no survey for this hole
    c = res.table("collar").set_index("Hole_ID")
    # BRC-003 is vertical (dip +90, positive-down convention): E/N stay at the collar
    b3 = r[r["Hole_ID"] == "BRC003"]
    assert np.allclose(b3["Easting"], c.loc["BRC003", "Easting"])
    assert np.allclose(b3["Elevation"], c.loc["BRC003", "Elevation"] - b3["Depth_m"])


def test_dip_convention_detection():
    assert detect_dip_convention([-60, -90, -55]) == ("negative_down", "INFERRED_ALL_NEGATIVE")
    assert detect_dip_convention([60, 75]) == ("positive_down", "INFERRED_ALL_POSITIVE")
    assert detect_dip_convention([60, -75])[1] == "AMBIGUOUS_MIXED_SIGNS"
    assert detect_dip_convention([60, -75], "negative_down") == ("negative_down", "CONFIRMED_BY_USER")


# ------------------------------------------------------------------ missing elevation
def test_missing_elevation_relative_only_never_zero(alpha_result):
    res = alpha_result
    r = res.table("pxrf_3d_coordinates")
    h = r[r["Hole_ID"] == "FXDH2604"]
    assert len(h) == 34
    assert (h["Validation_Status"] == "RELATIVE_ONLY").all()
    assert (h["Coordinate_Mode"] == "RELATIVE").all()
    assert h["Elevation"].isna().all()  # Z never filled with 0 or a neighbour's value
    assert h["Rel_Elevation"].notna().all()
    comp = res.table("completeness").set_index("Hole_ID")
    assert not bool(comp.loc["FXDH2604", "In_3D_Model"])


def test_missing_elevation_no_neighbour_borrowing():
    collars = pd.DataFrame([
        {"Hole_ID": "A1", "Easting": 1000.0, "Northing": 2000.0, "Elevation": 500.0, "Azimuth": 0.0, "Dip": -90.0,
         "Total_Depth": 50.0},
        {"Hole_ID": "A2", "Easting": 1001.0, "Northing": 2000.0, "Elevation": np.nan, "Azimuth": 0.0, "Dip": -90.0,
         "Total_Depth": 50.0}])
    trajs, issues = build_trajectories(collars, pd.DataFrame(columns=["Hole_ID", "Depth_m", "Azimuth", "Dip"]),
                                       "negative_down")
    e, n, z, rz = trajs["A2"].positions([10.0])
    assert math.isnan(z[0]) and rz[0] == pytest.approx(-10.0)
    assert trajs["A2"].coord_mode == "RELATIVE"
    assert any(i.code == "NO_ELEVATION" and i.hole_id == "A2" for i in issues)


def test_no_orientation_not_placed():
    collars = pd.DataFrame([{"Hole_ID": "A3", "Easting": 1.0e5, "Northing": 5.0e6, "Elevation": 10.0,
                             "Azimuth": np.nan, "Dip": np.nan, "Total_Depth": 50.0}])
    trajs, issues = build_trajectories(collars, pd.DataFrame(columns=["Hole_ID", "Depth_m", "Azimuth", "Dip"]),
                                       "negative_down")
    assert trajs["A3"].method == "NO_TRAJECTORY"
    assert any(i.code == "NO_ORIENTATION" for i in issues)


# ------------------------------------------------------------------ CRS
def test_crs_stated_in_source(alpha_result):
    res = alpha_result
    crs = res.qaqc_report["crs"]
    assert crs["status"] == "STATED_IN_SOURCE" and crs["epsg"] == 32648


def test_unknown_crs_no_fabricated_epsg(beta_result):
    res = beta_result
    q = res.qaqc_report
    assert q["crs"]["status"] == "UNKNOWN" and q["crs"]["epsg"] is None
    assert any(i["code"] == "CRS_UNKNOWN" for i in q["issues"])


@pytest.mark.parametrize("texts,status,epsg", [
    (["EPSG:32648"], "STATED_IN_SOURCE", 32648),
    (["WGS84 UTM 48N"], "STATED_IN_SOURCE", 32648),
    (["UTM zone 48"], "PARTIAL", None),  # no hemisphere / datum: no EPSG invented
    (["EPSG:32648", "EPSG:4326"], "CONFLICTING", None),
    (["Local grid"], "UNKNOWN", None),
])
def test_crs_detection_rules(texts, status, epsg):
    out = detect_crs(texts)
    assert out["status"] == status and out["epsg"] == epsg
