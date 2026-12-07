"""Trajectory geometry.

Conventions used internally:
* azimuth: degrees clockwise from grid north.
* dip_down: angle below horizontal in degrees (90 = vertical down).
* Positions are (Easting, Northing, Z-up) offsets from the collar.

Straight hole (spec 12.1):
    E = E0 + depth*cos(dip)*sin(az);  N = N0 + depth*cos(dip)*cos(az);  Z = Z0 - depth*sin(dip)
Survey (spec 12.2): Minimum Curvature, with exact interpolation along each circular arc.
"""

from __future__ import annotations

import numpy as np


def unit_vector(azimuth_deg: float, dip_down_deg: float) -> np.ndarray:
    az, dp = np.radians(azimuth_deg), np.radians(dip_down_deg)
    return np.array([np.cos(dp) * np.sin(az), np.cos(dp) * np.cos(az), -np.sin(dp)])


def straight_offsets(azimuth_deg: float, dip_down_deg: float, depths) -> np.ndarray:
    d = np.asarray(depths, dtype=float)
    return np.outer(d, unit_vector(azimuth_deg, dip_down_deg))


class MinimumCurvature:
    """Stations (md, azimuth, dip_down) -> offsets at any measured depth."""

    def __init__(self, md, azimuth, dip_down):
        md = np.asarray(md, dtype=float)
        order = np.argsort(md)
        self.md = md[order]
        self.t = np.array([unit_vector(a, d) for a, d in zip(np.asarray(azimuth, float)[order],
                                                            np.asarray(dip_down, float)[order])])
        n = len(self.md)
        self.p = np.zeros((n, 3))
        self.dl = np.zeros(max(n - 1, 0))
        for i in range(1, n):
            t1, t2 = self.t[i - 1], self.t[i]
            length = self.md[i] - self.md[i - 1]
            # 2*asin(|t2-t1|/2) is exact for small angles (arccos of a dot product is not:
            # identical stations would give ~1e-8 instead of 0).
            dl = float(2.0 * np.arcsin(min(1.0, np.linalg.norm(t2 - t1) / 2.0)))
            self.dl[i - 1] = dl
            rf = 1.0 if dl < 1e-7 else (2.0 / dl) * np.tan(dl / 2.0)
            self.p[i] = self.p[i - 1] + (length / 2.0) * rf * (t1 + t2)

    def offsets(self, depths) -> np.ndarray:
        d = np.atleast_1d(np.asarray(depths, dtype=float))
        out = np.full((len(d), 3), np.nan)
        for k, s in enumerate(d):
            if np.isnan(s):
                continue
            if s <= self.md[0]:
                out[k] = self.p[0] + (s - self.md[0]) * self.t[0]
                continue
            if s >= self.md[-1]:
                out[k] = self.p[-1] + (s - self.md[-1]) * self.t[-1]
                continue
            i = int(np.searchsorted(self.md, s, side="right")) - 1
            length = self.md[i + 1] - self.md[i]
            ds = s - self.md[i]
            t1, t2, dl = self.t[i], self.t[i + 1], self.dl[i]
            if dl < 1e-7 or length <= 0:
                out[k] = self.p[i] + ds * t1
                continue
            radius = length / dl
            theta = dl * ds / length
            # Exact point on the arc. Cancellation-free form of
            # (cos(dl-theta) - cos(dl)) * t1 + (1 - cos(theta)) * t2:
            half = np.sin(theta / 2.0)
            out[k] = self.p[i] + (radius / np.sin(dl)) * (
                2.0 * np.sin(dl - theta / 2.0) * half * t1 + 2.0 * half * half * t2)
        return out
