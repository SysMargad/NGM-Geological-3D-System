"""Hole trajectories and reading coordinates.

Trajectory_Method values:
    SURVEY_MINIMUM_CURVATURE  downhole survey present (>= 1 station with azimuth and dip)
    STRAIGHT_ASSUMED          collar azimuth/dip only - a straight hole is ASSUMED
    NO_TRAJECTORY             orientation unknown: not placed in 3D
Coordinate_Mode values:
    ABSOLUTE   collar E, N and Z known
    RELATIVE   collar E, N known, Z unknown: relative-depth preview only (Z = 0 at collar).
               Never mixed into the absolute model; Z is never set to 0 or borrowed.
    NONE       collar easting/northing unknown or invalid
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..models import Issue
from .geometry import MinimumCurvature, straight_offsets

SURVEY = "SURVEY_MINIMUM_CURVATURE"
STRAIGHT = "STRAIGHT_ASSUMED"
NONE_METHOD = "NO_TRAJECTORY"


def detect_dip_convention(dips, override: str | None = None) -> tuple[str, str]:
    if override in ("negative_down", "positive_down"):
        return override, "CONFIRMED_BY_USER"
    vals = np.array([d for d in dips if d is not None and not np.isnan(d) and d != 0], dtype=float)
    if len(vals) == 0:
        return "unknown", "NO_DIP_VALUES"
    if (vals < 0).all():
        return "negative_down", "INFERRED_ALL_NEGATIVE"
    if (vals > 0).all():
        return "positive_down", "INFERRED_ALL_POSITIVE"
    return "mixed", "AMBIGUOUS_MIXED_SIGNS"


def dip_down(dip: float, convention: str) -> float:
    if convention == "negative_down":
        return -dip
    if convention == "positive_down":
        return dip
    return abs(dip)  # mixed/unknown: surface holes assumed to go down; reported as a warning


@dataclass
class HoleTrajectory:
    hole_id: str
    method: str
    coord_mode: str
    e0: float | None
    n0: float | None
    z0: float | None
    eoh: float | None
    stations: int = 0
    _mc: MinimumCurvature | None = None
    _az: float | None = None
    _dip: float | None = None

    def offsets(self, depths) -> np.ndarray:
        d = np.atleast_1d(np.asarray(depths, dtype=float))
        if self.method == SURVEY and self._mc is not None:
            return self._mc.offsets(d)
        if self.method == STRAIGHT:
            return straight_offsets(self._az, self._dip, d)
        return np.full((len(d), 3), np.nan)

    def positions(self, depths) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return (E, N, Z_absolute or NaN, Z_relative_to_collar)."""
        off = self.offsets(depths)
        if self.coord_mode == "NONE":
            nan = np.full(len(off), np.nan)
            return nan, nan, nan, off[:, 2]
        e = self.e0 + off[:, 0]
        n = self.n0 + off[:, 1]
        z = (self.z0 + off[:, 2]) if self.coord_mode == "ABSOLUTE" else np.full(len(off), np.nan)
        return e, n, z, off[:, 2]


def build_trajectories(collars: pd.DataFrame, surveys: pd.DataFrame,
                       convention: str) -> tuple[dict[str, HoleTrajectory], list[Issue]]:
    issues: list[Issue] = []
    trajs: dict[str, HoleTrajectory] = {}
    by_hole = {h: g.sort_values("Depth_m") for h, g in surveys.groupby("Hole_ID")} if len(surveys) else {}
    for _, c in collars.iterrows():
        hid = c["Hole_ID"]
        e0, n0, z0 = c["Easting"], c["Northing"], c["Elevation"]
        has_xy = pd.notna(e0) and pd.notna(n0)
        mode = "ABSOLUTE" if has_xy and pd.notna(z0) else ("RELATIVE" if has_xy else "NONE")
        eoh = c["Total_Depth"] if pd.notna(c["Total_Depth"]) else None
        az, dp = c["Azimuth"], c["Dip"]
        if pd.notna(dp) and abs(dp) == 90 and pd.isna(az):
            az = 0.0  # vertical: azimuth does not affect the path
        st = by_hole.get(hid)
        st = st[st["Azimuth"].notna() & st["Dip"].notna()] if st is not None else None
        if mode == "RELATIVE":
            issues.append(Issue("WARNING", "NO_ELEVATION", "Collar elevation missing: hole shown only in the "
                                "relative-depth preview (Z not filled with 0 or a neighbour's value)", hole_id=hid))
        if mode == "NONE":
            issues.append(Issue("ERROR", "INVALID_COORDINATES", "Collar easting/northing missing or invalid",
                                hole_id=hid))
        if st is not None and len(st) >= 1:
            md = st["Depth_m"].tolist()
            azs = st["Azimuth"].tolist()
            dips = [dip_down(d, convention) for d in st["Dip"]]
            if md[0] > 0:
                if pd.notna(az) and pd.notna(dp):
                    md, azs, dips = [0.0] + md, [az] + azs, [dip_down(dp, convention)] + dips
                else:
                    md, azs, dips = [0.0] + md, [azs[0]] + azs, [dips[0]] + dips
                    issues.append(Issue("INFO", "SURVEY_COLLAR_ORIENTATION_FROM_FIRST_STATION",
                                        "No collar az/dip: first survey station orientation used from 0 m",
                                        hole_id=hid))
            trajs[hid] = HoleTrajectory(hid, SURVEY, mode, e0, n0, z0, eoh, stations=len(st),
                                        _mc=MinimumCurvature(md, azs, dips))
        elif pd.notna(az) and pd.notna(dp):
            trajs[hid] = HoleTrajectory(hid, STRAIGHT, mode, e0, n0, z0, eoh, _az=float(az),
                                        _dip=dip_down(float(dp), convention))
        else:
            trajs[hid] = HoleTrajectory(hid, NONE_METHOD, mode, e0, n0, z0, eoh)
            issues.append(Issue("ERROR", "NO_ORIENTATION", "Azimuth/dip missing and no downhole survey: "
                                "hole not placed in 3D", hole_id=hid))
    return trajs, issues


def locate(readings: pd.DataFrame, trajs: dict[str, HoleTrajectory]) -> pd.DataFrame:
    """Add Easting/Northing/Elevation/Rel_Elevation/Trajectory_Method/Coordinate_Mode."""
    out = readings.copy()
    for c in ("Easting", "Northing", "Elevation", "Rel_Elevation"):
        out[c] = np.nan
    out["Trajectory_Method"] = None
    out["Coordinate_Mode"] = None
    for hid, idx in out.groupby("Hole_ID").groups.items():
        tr = trajs.get(hid)
        if tr is None:
            continue
        depths = out.loc[idx, "Depth_m"].to_numpy(dtype=float)
        e, n, z, rz = tr.positions(depths)
        out.loc[idx, "Easting"] = e
        out.loc[idx, "Northing"] = n
        out.loc[idx, "Elevation"] = z
        out.loc[idx, "Rel_Elevation"] = rz
        out.loc[idx, "Trajectory_Method"] = tr.method
        out.loc[idx, "Coordinate_Mode"] = tr.coord_mode
    if "Exclusion_Reason" in out.columns:
        # A depth above the collar or beyond EOH is not inside the drilled hole: no position is invented.
        bad = out["Exclusion_Reason"].isin(["NEGATIVE_DEPTH", "DEPTH_GT_EOH"])
        out.loc[bad, ["Easting", "Northing", "Elevation", "Rel_Elevation"]] = np.nan
        out.loc[bad, "Coordinate_Mode"] = "NONE"
    return out


def _positive_depth(v) -> float | None:
    """A usable trace length: finite and > 0. NaN (e.g. a hole whose readings all lack a depth),
    infinity, None and text are not lengths - no trace is drawn for them."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) and f > 0 else None


MAX_TRACE_POINTS = 5000  # bounds memory for an implausible EOH (a typo such as 1e9 m)


def trace_polylines(trajs: dict[str, HoleTrajectory], max_depth: dict[str, float],
                    step: float = 2.0) -> pd.DataFrame:
    """Hole traces from 0 to EOH (or the deepest reading when EOH is unknown)."""
    rows = []
    for hid, tr in sorted(trajs.items(), key=lambda kv: str(kv[0])):
        if tr.method == NONE_METHOD or tr.coord_mode == "NONE":
            continue
        eoh = _positive_depth(tr.eoh)
        end = eoh if eoh is not None else _positive_depth(max_depth.get(hid))
        if end is None:
            continue
        stride = max(step, end / MAX_TRACE_POINTS)
        depths = np.unique(np.concatenate([np.arange(0.0, end, stride), [end]]))
        e, n, z, rz = tr.positions(depths)
        for d, a, b, c, r in zip(depths, e, n, z, rz):
            rows.append({"Hole_ID": hid, "Depth_m": float(d), "Easting": float(a), "Northing": float(b),
                         "Elevation": None if np.isnan(c) else float(c), "Rel_Elevation": float(r),
                         "Trajectory_Method": tr.method, "Coordinate_Mode": tr.coord_mode,
                         "Depth_Basis": "EOH" if eoh is not None else "DEEPEST_READING"})
    return pd.DataFrame(rows)
