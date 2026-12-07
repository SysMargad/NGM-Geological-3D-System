"""Optional collar elevation from a confirmed DTM (ESRI ASCII grid).

Used only when the schema mapping names the DTM file and a person confirmed that it
is in the same CRS as the collars. Filled elevations are tagged Elevation_Source=DTM.
"""

from __future__ import annotations

import io

import numpy as np


class AsciiGrid:
    def __init__(self, data: bytes):
        text = io.StringIO(data.decode("utf-8", errors="replace"))
        header: dict[str, float] = {}
        while True:
            pos = text.tell()
            line = text.readline()
            parts = line.split()
            if len(parts) == 2 and parts[0].isalpha() or (len(parts) == 2 and parts[0].lower().startswith(
                    ("ncols", "nrows", "xll", "yll", "cellsize", "nodata"))):
                header[parts[0].lower()] = float(parts[1])
            else:
                text.seek(pos)
                break
        self.ncols, self.nrows = int(header["ncols"]), int(header["nrows"])
        self.cell = header["cellsize"]
        self.nodata = header.get("nodata_value", -9999.0)
        corner = "xllcorner" in header
        self.x0 = header.get("xllcorner", header.get("xllcenter", 0.0)) + (0 if not corner else self.cell / 2)
        self.y0 = header.get("yllcorner", header.get("yllcenter", 0.0)) + (0 if not corner else self.cell / 2)
        z = np.loadtxt(text, dtype=float).reshape(self.nrows, self.ncols)
        z[z == self.nodata] = np.nan
        self.z = z[::-1]  # row 0 = southernmost

    def sample(self, x: float, y: float) -> float | None:
        fx, fy = (x - self.x0) / self.cell, (y - self.y0) / self.cell
        i, j = int(np.floor(fy)), int(np.floor(fx))
        if i < 0 or j < 0 or i + 1 >= self.nrows or j + 1 >= self.ncols:
            return None
        dy, dx = fy - i, fx - j
        q = self.z[i:i + 2, j:j + 2]
        if np.isnan(q).any():
            return None
        v = (q[0, 0] * (1 - dx) * (1 - dy) + q[0, 1] * dx * (1 - dy) + q[1, 0] * (1 - dx) * dy + q[1, 1] * dx * dy)
        return float(v)
