"""Sample-ID parsing, LOD handling, unit conversion."""

from __future__ import annotations

import pytest

from ngm3d.parsers.sample_id import SampleIdParser, canon_hole_id, depth_range_from_name
from ngm3d.parsers.values import (BELOW_LOD, MISSING, NEGATIVE_VALUE, NON_NUMERIC, OK, ValueParser, parse_number,
                                  sig_round, unit_factor, unit_in_text, unit_key)

KNOWN = ["ABDH2601", "ABDH2602", "BRC001"]


# ------------------------------------------------------------------ sample ID
@pytest.mark.parametrize("sample,hole,d_from,d_to", [
    ("ABDH2601_12", "ABDH2601", 12.0, None),
    ("ABDH2601-12.5", "ABDH2601", 12.5, None),
    ("ABDH2601 12,5", "ABDH2601", 12.5, None),
    ("ABDH2602_10-12", "ABDH2602", 10.0, 12.0),
    ("abdh2601_7", "ABDH2601", 7.0, None),
    ("BRC-001_33", "BRC001", 33.0, None),
])
def test_sample_id_parsing(sample, hole, d_from, d_to):
    r = SampleIdParser(KNOWN).parse(sample)
    assert r.status == "MATCHED"
    assert r.hole_id == hole
    assert r.depth_from == d_from and r.depth_to == d_to


def test_sample_id_interval_midpoint_depth():
    r = SampleIdParser(KNOWN).parse("ABDH2602_10-12")
    assert r.depth == pytest.approx(11.0)


def test_sample_id_unknown_hole_is_not_guessed():
    r = SampleIdParser(KNOWN).parse("DTHD2601_12")  # typo: letters swapped
    assert r.status == "UNKNOWN_HOLE"
    assert r.hole_id is None
    assert r.candidate == "DTHD2601"


def test_sample_id_without_hole():
    r = SampleIdParser(KNOWN).parse("OREAS 45e")
    assert r.status == "NO_HOLE" and r.hole_id is None


def test_sample_id_without_depth():
    r = SampleIdParser(KNOWN).parse("ABDH2601")
    assert r.hole_id == "ABDH2601" and r.depth is None


def test_canonical_hole_id():
    assert canon_hole_id(" abdh-2601 ") == "ABDH2601"
    assert canon_hole_id(None) is None


def test_depth_range_from_file_name():
    assert depth_range_from_name("ABDH2601_Vanta_pXRF_(20-40m).xlsx") == (20.0, 40.0)
    assert depth_range_from_name("FXDH2606_pXRF_20-30m_CHECK_FXDH2601_1-5m.xlsx") == (1.0, 30.0)
    assert depth_range_from_name("Collar_2026.xlsx") is None


# ------------------------------------------------------------------ LOD / special values
@pytest.mark.parametrize("raw", ["<LOD", "< LOD", "ND", "n.d.", "BDL", "<DL"])
def test_lod_tokens_never_zero(raw):
    p = ValueParser().parse(raw)
    assert p.flag == BELOW_LOD
    assert p.value is None  # never converted to 0


def test_lod_with_limit_keeps_detection_limit():
    p = ValueParser().parse("<5")
    assert p.flag == BELOW_LOD and p.value is None and p.detection_limit == 5.0


@pytest.mark.parametrize("raw,flag", [(None, MISSING), ("", MISSING), ("N/A", MISSING), ("-", MISSING),
                                      ("-3.2", NEGATIVE_VALUE), (-1, NEGATIVE_VALUE), ("abc", NON_NUMERIC),
                                      ("12.5", OK), (0, OK)])
def test_value_flags(raw, flag):
    assert ValueParser().parse(raw).flag == flag


def test_zero_is_a_real_value_not_lod():
    p = ValueParser().parse(0)
    assert p.flag == OK and p.value == 0.0


@pytest.mark.parametrize("raw,dc,expected", [("1,5", None, 1.5), ("1.234,5", None, 1234.5), ("1,234.5", None, 1234.5),
                                             ("5012345,6", True, 5012345.6), ("12 m", None, 12.0),
                                             ("1,234", False, 1234.0)])
def test_number_parsing(raw, dc, expected):
    assert parse_number(raw, dc) == pytest.approx(expected)


# ------------------------------------------------------------------ units
def test_unit_keys():
    assert unit_key("ppm") == "ppm"
    assert unit_key("mg/kg") == "ppm"
    assert unit_key("%") == "percent"
    assert unit_key("wt%") == "percent"
    assert unit_key("ppb") == "ppb"
    assert unit_key("cps") is None
    assert unit_in_text("Fe (%)") == "percent"
    assert unit_in_text("Cu ppm") == "ppm"


def test_unit_conversion_factors():
    assert unit_factor("ppm") == 1.0
    assert unit_factor("percent") == 10_000.0  # 1 % = 10,000 ppm
    assert unit_factor("ppb") == pytest.approx(0.001)
    assert unit_factor(None) is None  # unknown units are never converted


def test_sig_round():
    assert sig_round(123456.0) == 123500.0
    assert sig_round(0.012345) == 0.01235
