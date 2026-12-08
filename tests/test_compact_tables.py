"""v4.8 compact in-memory tables: categorical labels, category-preserving merges, the session's packed
tables, one model build per terrain retry, and a production-scale SYNTHETIC workload (15,300 readings x
56 elements) processed within the memory the 512 MB instance can give it. Everything is generated in
memory; nothing is written."""

from __future__ import annotations

import time

import numpy as np
import pandas as pd
import pytest

import ngm3d.engine as engine
from ngm3d.normalization.pxrf import categorical_from_codes, compact_labels, concat_compact


def test_categorical_from_codes_sorts_by_text_and_keeps_missing():
    cats = ["ppm", None, "%", "ppb"]
    c = categorical_from_codes(np.array([0, 1, 2, 3, 0], dtype=np.int16), cats)
    assert list(c.categories) == ["%", "ppb", "ppm"]
    assert [None if pd.isna(x) else x for x in c] == ["ppm", None, "%", "ppb", "ppm"]
    assert c.codes.dtype == np.int8


def test_concat_compact_unites_categories_and_equals_a_plain_concat():
    a = compact_labels(pd.DataFrame({"Element": ["Cu", "Zn"], "Original_Unit": ["ppm", "%"], "v": [1.0, 2.0]}))
    b = compact_labels(pd.DataFrame({"Element": ["Au", "Cu"], "Original_Unit": ["ppb", None], "v": [3.0, 4.0]}))
    out = concat_compact([a, b])
    assert isinstance(out["Element"].dtype, pd.CategoricalDtype)
    assert isinstance(out["Original_Unit"].dtype, pd.CategoricalDtype)
    plain = pd.concat([a.astype(object), b.astype(object)], ignore_index=True)
    assert out["Element"].astype(object).tolist() == plain["Element"].tolist()
    assert [None if pd.isna(x) else x for x in out["Original_Unit"]] == ["ppm", "%", "ppb", None]
    assert out["v"].tolist() == [1.0, 2.0, 3.0, 4.0]
    assert concat_compact([a, b.iloc[:0]]) is a and len(concat_compact([])) == 0


def test_packed_session_tables_round_trip_exactly():
    df = pd.DataFrame({
        "Element": pd.Categorical(["Cu", "Zn", None, "Cu"]),
        "ppm": [1.5, np.nan, 3.0, 4.25],
        "n": np.array([1, 2, 3, 4], dtype=np.int64),
        "Original_Value": [1.5, "<LOD", None, 4],  # the source's own number or text, unchanged
        "when": pd.to_datetime(["2026-01-01", "2026-01-02", None, "2026-01-04"]),
    })
    df.attrs["source"] = "fixture"
    back = engine._unpack_frame(engine._pack_frame(df))
    pd.testing.assert_frame_equal(back.drop(columns="Original_Value"), df.drop(columns="Original_Value"))
    assert [None if pd.isna(x) else x for x in back["Original_Value"]] == [1.5, "<LOD", None, 4]
    assert isinstance(back["Element"].dtype, pd.CategoricalDtype) and back.attrs == {"source": "fixture"}
    assert type(back["Original_Value"][3]) is type(df["Original_Value"][3])


def test_mostly_numeric_object_column_packs_as_floats_and_keeps_every_cell():
    """Original_Value (the source's own cells): numbers stay the same Python floats, text, integers,
    NaN and None come back exactly - without hashing every number."""
    vals = [float(i) * 0.37 for i in range(3000)]
    vals[5], vals[6], vals[7], vals[8], vals[9] = "<LOD", 12, None, float("nan"), "n.d."
    df = pd.DataFrame({"Original_Value": pd.Series(vals, dtype=object)})
    p = engine._pack_frame(df)
    assert p["cols"][0][1] == "m" and engine._packed_size(p) > 0
    back = engine._unpack_frame(p)["Original_Value"].tolist()
    assert back[:5] == vals[:5] and back[10:] == vals[10:]
    assert back[5] == "<LOD" and back[6] == 12 and type(back[6]) is int and back[7] is None
    assert isinstance(back[8], float) and back[8] != back[8] and back[9] == "n.d."


pytest.importorskip("rasterio")
from ngm3d.engine import StageClock, process, terrain_update  # noqa: E402
from tests.test_targeted import Mem, acquisition, counts, req  # noqa: E402


def test_terrain_retry_builds_the_model_once(monkeypatch):
    con = Mem("1. Geological Data Acquisition", acquisition(photos=0, docs=2))
    monkeypatch.setattr(StageClock, "can_start_terrain", lambda self: False)
    first = process(con, req(), retain=True)
    monkeypatch.undo()
    calls = []
    real = engine._finish
    monkeypatch.setattr(engine, "_finish", lambda *a, **kw: calls.append(a[1].status) or real(*a, **kw))
    res = terrain_update(con, first.retained)
    assert res.ok and res.summary["terrain_status"] == "READY"
    assert len(calls) == 1, calls  # v4.7 built a pending model first and then the final one
    assert counts(res)["readings_total"] == counts(first)["readings_total"]


# ----------------------------------------------------------------------------- production-scale workload
@pytest.fixture(scope="module")
def workload(monkeypatch_module):
    from tests.fixtures import workload as wl

    monkeypatch_module.setenv("NGM_DEM_REPOSITORY_URLS", wl.REPO_URL)
    return wl, wl.connector(wl.dem_bytes(1500))


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def test_workload_keeps_every_reading_in_compact_tables(workload):
    from ngm3d.engine import ProcessRequest
    from ngm3d.util import memory_mb

    wl, con = workload
    before = memory_mb()[0]
    t0 = time.time()
    res = process(con, ProcessRequest(source_url=wl.URL), retain=True,
                  crs_provider=lambda: {"epsg": wl.EPSG})  # confirmed by the user, as in production
    exp = wl.expected_counts()
    s = res.summary
    assert res.ok, res.message
    assert s["holes_discovered"] == exp["holes"] and s["readings_total"] == exp["readings"]
    assert len(s["elements"]) == exp["elements"]
    assert s["terrain_status"] == "READY" and s["collars_dem_derived"] > 0  # DEM sampled for holes without RL
    values = res.base_tables.get("pxrf_values")
    if values is not None:  # compact: labels categorical, numbers float
        for c in ("Element", "Original_Unit", "Validation_Status"):
            assert isinstance(values[c].dtype, pd.CategoricalDtype), c
    # packed session tables stay small (they are what a terrain retry or Continue rebuilds from)
    assert res.retained and res.retained["size"] < 40 * 1024 * 1024
    after = memory_mb()[0]
    if before is not None and after is not None:
        assert after - before < 300, (before, after)  # v4.7 retained about 400 MB of Python memory here
    assert time.time() - t0 < 600
