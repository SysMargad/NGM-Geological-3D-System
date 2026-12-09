"""v4.9: collar coordinates -> WGS84 for the browser map (pyproj / PROJ), never a hand-written formula.

Everything is SYNTHETIC: coordinates are generic positions, not a project's collars."""

from __future__ import annotations

import math

import pytest

pyproj = pytest.importorskip("pyproj")

from ngm3d.geo import check_crs, map_payload, to_wgs84  # noqa: E402
from ngm3d.geo.wgs84 import decimate, elevation_status  # noqa: E402

# central meridian of each WGS 84 / UTM north zone used in Mongolia (zone 46 = 93 E ... zone 49 = 111 E)
UTM = {32646: 93.0, 32647: 99.0, 32648: 105.0, 32649: 111.0}


@pytest.mark.parametrize("epsg,cm", sorted(UTM.items()))
def test_utm_zones_46_to_49_central_meridian_and_round_trip(epsg, cm):
    lon, lat = to_wgs84(epsg, [500000.0], [0.0])  # false easting on the equator = the zone's origin
    assert lon == [pytest.approx(cm, abs=1e-7)] and lat == [pytest.approx(0.0, abs=1e-7)]
    fwd = pyproj.Transformer.from_crs(4326, epsg, always_xy=True)
    pts = [(cm - 2.5, 42.1), (cm, 46.0), (cm + 2.9, 50.4)]  # across the zone, the country's latitudes
    e, n = fwd.transform([p[0] for p in pts], [p[1] for p in pts])
    lon, lat = to_wgs84(epsg, list(e), list(n))
    for (lo, la), a, b in zip(pts, lon, lat):
        assert a == pytest.approx(lo, abs=1e-6) and b == pytest.approx(la, abs=1e-6)
    info = check_crs(epsg)
    assert info["ok"] and info["code"] == "OK" and not info["geographic"]
    w, s, e_, n_ = info["area"]
    assert w <= cm <= e_ and s >= -1 and n_ > 80  # northern-hemisphere zone


def test_geographic_crs_passes_longitude_latitude_through():
    lon, lat = to_wgs84(4326, [106.25, 110.5], [46.1, 44.9])
    assert lon == [106.25, 110.5] and lat == [46.1, 44.9]
    assert check_crs(4326)["geographic"] is True


def test_missing_or_non_finite_inputs_are_never_placed():
    lon, lat = to_wgs84(32648, [None, math.nan, 600100.0], [5100200.0, 5100200.0, None])
    assert lon == [None, None, None] and lat == [None, None, None]
    assert to_wgs84(32648, [], []) == ([], [])


def test_unknown_unsupported_and_vertical_crs_are_refused():
    assert check_crs(None)["code"] == "CRS_UNKNOWN"
    assert check_crs("abc")["code"] == "CRS_UNKNOWN"
    assert check_crs(99999)["code"] == "CRS_UNSUPPORTED"
    vertical = check_crs(5705)  # a vertical (height) CRS is never used to place collars
    assert vertical["code"] == "CRS_UNSUPPORTED" and not vertical["ok"]


def _geo(holes, traces=None):
    return {"holes": [{"id": h, "e": e, "n": n, "z": z, "zsrc": zs, "mode": "ABSOLUTE" if z is not None else "RELATIVE"}
                      for h, e, n, z, zs in holes], "traces": traces or {}}


GEO = _geo([("H1", 600100.0, 5100200.0, 1250.0, "MEASURED"), ("H2", 600300.0, 5100150.0, None, None),
            ("H3", 600250.0, 5100400.0, 1251.0, "DEM_DERIVED")],
           {"H1": [[600100.0, 5100200.0], [600120.0, 5100220.0], [600140.0, 5100240.0]], "H2": [[600300.0, 5100150.0]],
            "HX": [[1.0, 2.0], [3.0, 4.0]]})


def test_map_payload_places_collars_and_projects_traces():
    out = map_payload(GEO, {"epsg": 32648, "status": "STATED_IN_SOURCE", "text": "EPSG:32648"})
    assert out["status"] == "OK" and out["crs"]["epsg"] == 32648 and "UTM zone 48N" in out["crs"]["name"]
    assert [h["id"] for h in out["holes"]] == ["H1", "H2", "H3"]
    assert {h["id"]: h["z_status"] for h in out["holes"]} == {"H1": "MEASURED", "H2": "UNKNOWN", "H3": "DEM_DERIVED"}
    for h in out["holes"]:
        assert set(h) == {"id", "lat", "lon", "z", "mode", "z_status", "in_crs_area"}  # no geological attribute
        assert 105 < h["lon"] < 107 and 45 < h["lat"] < 47 and h["in_crs_area"]
    assert out["holes"][1]["z"] is None  # an unknown elevation stays unknown (never 0, never borrowed)
    assert set(out["traces"]) == {"H1"}  # one-point trace skipped, unknown hole never drawn
    assert len(out["traces"]["H1"]) == 3 and out["traces"]["H1"][0] == [out["holes"][0]["lat"], out["holes"][0]["lon"]]
    b = out["bounds"]
    assert b["south"] <= b["north"] and b["west"] <= b["east"]


def test_collars_outside_the_crs_area_are_reported_never_moved():
    geo = _geo([("H1", 600100.0, -1100200.0, 1250.0, "MEASURED"), ("H2", 600300.0, 5100150.0, 1240.0, "MEASURED")])
    out = map_payload(geo, {"epsg": 32648, "status": "CONFIRMED_BY_USER"})
    assert out["status"] == "OUTSIDE_CRS_AREA" and out["outside_area"] == ["H1"]
    h1 = out["holes"][0]
    assert h1["lat"] < -5 and h1["in_crs_area"] is False  # placed where the CRS says - not corrected
    assert "nothing was moved" in out["message"]


def test_no_crs_means_nothing_is_placed():
    out = map_payload(GEO, {"epsg": None, "status": "UNKNOWN"})
    assert out["status"] == "CRS_UNKNOWN" and out["holes"] == [] and out["holes_waiting"] == 3
    out = map_payload(GEO, {"epsg": 5705, "status": "CONFIRMED_BY_USER"})
    assert out["status"] == "CRS_UNSUPPORTED" and out["holes"] == []
    assert map_payload({"holes": []}, {"epsg": 32648})["status"] == "NO_COLLARS"


def test_elevation_status_never_promotes_unknown():
    assert elevation_status(None, "MEASURED") == "UNKNOWN"
    assert elevation_status(math.nan, None) == "UNKNOWN"
    assert elevation_status(1200.0, "MEASURED") == "MEASURED"
    assert elevation_status(1200.0, "DEM_DERIVED") == "DEM_DERIVED"


def test_decimate_keeps_the_ends():
    pts = [[float(i), float(i)] for i in range(500)]
    d = decimate(pts, 60)
    assert len(d) == 60 and d[0] == pts[0] and d[-1] == pts[-1]
    assert decimate(pts[:10], 60) == pts[:10]
