"""Collar positions in the project CRS -> WGS84 latitude / longitude (EPSG:4326) for the browser map.

v4.9. The transformation is done with pyproj (PROJ), never with a hand-written formula. The CRS is never
guessed: only an EPSG code stated in the source or confirmed by the signed-in user is used. A position
that cannot be transformed, or that falls outside the CRS's area of use, is reported - never moved.
The result goes only to the page of the session that owns the model; this module calls no external
service and stores nothing.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Iterable, Sequence

# a collar a little outside the official area of use is normal (UTM is used across zone borders); far
# outside means the CRS is probably wrong - reported, never corrected
AREA_MARGIN_DEG = 0.5


@lru_cache(maxsize=32)
def _crs_info(epsg: int) -> dict[str, Any]:
    from pyproj import CRS
    from pyproj.exceptions import CRSError

    try:
        crs = CRS.from_epsg(int(epsg))
    except (CRSError, ValueError, TypeError) as exc:
        return {"ok": False, "epsg": epsg, "code": "CRS_UNSUPPORTED",
                "message": f"EPSG:{epsg} is not a coordinate reference system known to PROJ ({type(exc).__name__})."}
    if not (crs.is_projected or crs.is_geographic) or crs.is_vertical or len(crs.axis_info) < 2:
        return {"ok": False, "epsg": epsg, "code": "CRS_UNSUPPORTED", "name": crs.name,
                "message": f"EPSG:{epsg} ({crs.name}) is not a horizontal (projected or geographic) CRS."}
    aou = crs.area_of_use
    return {"ok": True, "epsg": int(epsg), "code": "OK", "name": crs.name, "geographic": bool(crs.is_geographic),
            "area": [aou.west, aou.south, aou.east, aou.north] if aou else None,
            "area_name": aou.name if aou else None}


def check_crs(epsg: Any) -> dict[str, Any]:
    """Whether an EPSG code can be used for the map: name, kind and area of use (no data involved)."""
    try:
        code = int(epsg)
    except (TypeError, ValueError):
        return {"ok": False, "epsg": None, "code": "CRS_UNKNOWN", "message": "No EPSG code is known for the collars."}
    return dict(_crs_info(code))


@lru_cache(maxsize=32)
def _transformer(epsg: int):
    from pyproj import Transformer

    # always_xy: (easting, northing) / (longitude, latitude) order regardless of the CRS's axis order
    return Transformer.from_crs(int(epsg), 4326, always_xy=True)


def to_wgs84(epsg: int, xs: Sequence[float], ys: Sequence[float]) -> tuple[list[float | None], list[float | None]]:
    """(longitudes, latitudes) of the points; None where the input is missing or PROJ returns no finite
    position. The input order is (easting, northing) - or (longitude, latitude) for a geographic CRS."""
    xs = [float(x) if x is not None and math.isfinite(float(x)) else math.nan for x in xs]
    ys = [float(y) if y is not None and math.isfinite(float(y)) else math.nan for y in ys]
    if not xs:
        return [], []
    lon, lat = _transformer(int(epsg)).transform(xs, ys, errcheck=False)
    lon = [lon] if isinstance(lon, float) else list(lon)
    lat = [lat] if isinstance(lat, float) else list(lat)
    out_lon: list[float | None] = []
    out_lat: list[float | None] = []
    for a, b in zip(lon, lat):
        ok = math.isfinite(a) and math.isfinite(b) and -180.0 <= a <= 180.0 and -90.0 <= b <= 90.0
        out_lon.append(round(a, 7) if ok else None)
        out_lat.append(round(b, 7) if ok else None)
    return out_lon, out_lat


def _inside(area: Sequence[float] | None, lon: float, lat: float) -> bool:
    if not area:
        return True
    w, s, e, n = area
    m = AREA_MARGIN_DEG
    if w <= e:
        in_lon = w - m <= lon <= e + m
    else:  # an area of use across the antimeridian
        in_lon = lon >= w - m or lon <= e + m
    return in_lon and s - m <= lat <= n + m


def elevation_status(z: Any, zsrc: str | None) -> str:
    """MEASURED (survey) / DEM_DERIVED (legacy raster workflow) / UNKNOWN. Google estimates are made in the
    browser on request and are never part of this status."""
    if z is None or (isinstance(z, float) and math.isnan(z)):
        return "UNKNOWN"
    return "DEM_DERIVED" if zsrc == "DEM_DERIVED" else "MEASURED"


def map_payload(geo: dict[str, Any], crs: dict[str, Any] | None) -> dict[str, Any]:
    """The browser map of one model: WGS84 collar positions and surface projections of the drillhole traces.

    `geo` = ModelResult.geo_context ({"holes": [{id, e, n, z, zsrc, mode}], "traces": {id: [[e, n], ...]}});
    `crs` = the model's collar CRS ({"epsg", "status", ...}). Without an EPSG code nothing is placed."""
    holes_in = list((geo or {}).get("holes") or [])
    crs = crs or {}
    base = {"crs": {"epsg": crs.get("epsg"), "status": crs.get("status") or "UNKNOWN", "text": crs.get("text")},
            "holes": [], "traces": {}, "bounds": None, "outside_area": [], "not_transformed": []}
    if not holes_in:
        return {**base, "status": "NO_COLLARS", "message": "No collar with coordinates is in this model."}
    info = check_crs(crs.get("epsg"))
    base["crs"].update({k: info.get(k) for k in ("name", "area", "area_name", "geographic")})
    if not info["ok"]:
        return {**base, "status": info["code"], "message": info["message"],
                "holes_waiting": len(holes_in)}
    epsg = int(info["epsg"])
    lon, lat = to_wgs84(epsg, [h.get("e") for h in holes_in], [h.get("n") for h in holes_in])
    holes: list[dict[str, Any]] = []
    for h, a, b in zip(holes_in, lon, lat):
        if a is None or b is None:
            base["not_transformed"].append(h.get("id"))
            continue
        inside = _inside(info.get("area"), a, b)
        if not inside:
            base["outside_area"].append(h.get("id"))
        holes.append({"id": h.get("id"), "lat": b, "lon": a, "z": h.get("z"), "mode": h.get("mode"),
                      "z_status": elevation_status(h.get("z"), h.get("zsrc")), "in_crs_area": inside})
    traces: dict[str, list[list[float]]] = {}
    placed = {h["id"] for h in holes}
    for hid, pts in ((geo or {}).get("traces") or {}).items():
        if hid not in placed or not pts:
            continue
        tl, tb = to_wgs84(epsg, [p[0] for p in pts], [p[1] for p in pts])
        line = [[b, a] for a, b in zip(tl, tb) if a is not None and b is not None]
        if len(line) >= 2:
            traces[hid] = line
    if holes:
        la = [h["lat"] for h in holes]
        lo = [h["lon"] for h in holes]
        base["bounds"] = {"south": min(la), "west": min(lo), "north": max(la), "east": max(lo)}
    status = "OK" if holes and not base["outside_area"] else "OUTSIDE_CRS_AREA" if holes else "NOT_TRANSFORMED"
    msg = {"OK": f"{len(holes)} collar(s) placed from EPSG:{epsg} ({info.get('name')}).",
           "OUTSIDE_CRS_AREA": f"{len(base['outside_area'])} collar(s) fall outside the area of use of EPSG:{epsg} "
                               f"({info.get('area_name') or info.get('name')}): the CRS is probably not the one of "
                               "the coordinates. Check the collar CRS; nothing was moved.",
           "NOT_TRANSFORMED": f"No collar could be transformed from EPSG:{epsg}."}[status]
    return {**base, "status": status, "message": msg, "holes": holes, "traces": traces}


def decimate(points: Iterable[Sequence[float]], limit: int) -> list[list[float]]:
    """At most `limit` points of a polyline, always keeping the first and the last."""
    pts = [list(p) for p in points]
    n = len(pts)
    if n <= limit or limit < 2:
        return pts
    step = (n - 1) / (limit - 1)
    return [pts[min(n - 1, round(i * step))] for i in range(limit)]
