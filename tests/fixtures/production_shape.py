"""SYNTHETIC production-shaped terrain fixture (v5.1). NOT real exploration data.

The shape of a real project's terrain sources, with made-up names and values:
- a central DEM repository whose root holds the project's 0.5 m UAV LiDAR DEM (named for the project, striped,
  uncompressed, no overviews, ~1.288 GB) next to an ECW orthophoto (+ .eww / .prj) and other sites' DEMs;
- the DEM holds elevations ONLY over the survey footprints around the drill areas - elsewhere a fill value,
  by default UNDECLARED (no NoData tag) - so the centre and the quadrants of its bounding box are NoData;
- a project folder with 65 more rasters: orthophoto tiles, FeOx indices, geological maps, hillshades and
  unnamed rasters (67 terrain candidates with the repository DEM and ECW; the other sites' DEMs are not candidates);
- the workload's collar table (every 6th hole without an RL) without a stated CRS.

The DEM is VIRTUAL: a GeoTIFF header built here, and pixel bytes computed for each requested byte range - the
1.288 GB file is never held in memory, written to disk or committed. Reads are counted like Drive ranges.
"""

from __future__ import annotations

import hashlib
import math
import struct
from pathlib import PurePosixPath

import numpy as np

from ngm3d.connectors.memory import InMemoryConnector
from ngm3d.models import SourceFile

from . import workload as wl

DEM_NAME = "FixtureWorkload_UAVLiDAR_DEM_0p5m_EPSG32649_Baltic77.tif"
ECW_NAME = "FixtureWorkload_UAV_Orthomosaic.ecw"
REPO_NAME = "UAVLiDAR_DEM_0P5m"
EPSG = wl.EPSG
RES = 0.5
W, H = 18000, 17890  # 18000 x 17890 float32 = 1,288,080,000 pixel bytes
TOP = wl.SHAPE_TOP  # the bounding box is offset so that its centre lies between the survey footprints
FOOTPRINT_M = wl.FOOTPRINT_M
CLUSTERS = wl.CLUSTERS  # workload.holes(): three collar groups


class VirtualFile:
    """A file whose bytes exist only when a range is requested."""

    size = 0

    def read(self, start: int, end: int) -> bytes:  # inclusive end, like a Drive range
        raise NotImplementedError


class NeverRead(VirtualFile):
    """A large file that must never be read (an ECW this GDAL cannot decode: rejected before any read)."""

    def __init__(self, size: int):
        self.size = int(size)

    def read(self, start: int, end: int) -> bytes:
        raise AssertionError("this file must never be read")


class VirtualStripedDEM(VirtualFile):
    """Striped (1 row per strip), uncompressed float32 GeoTIFF without overviews, EPSG:32649 (+ an optional
    vertical CRS key). Elevation = workload.surface_z inside the survey footprints, `fill` elsewhere."""

    def __init__(self, fill: float = -9999.0, declare_nodata: bool = False, vertical_epsg: int | None = None,
                 footprints: list[tuple[float, float, float]] | None = None, width: int = W, height: int = H,
                 res: float = RES, x0: float = wl.X0, top: float = TOP, offset_m: float = 0.0):
        self.w, self.h, self.res, self.x0, self.top = width, height, res, x0, top
        self.fill, self.offset_m = np.float32(fill), offset_m
        self.footprints = footprints if footprints is not None else [(x, y, FOOTPRINT_M) for x, y in CLUSTERS]
        self.row_bytes = width * 4
        self.header = self._header(declare_nodata, vertical_epsg)
        self.data_start = len(self.header)
        self.size = self.data_start + self.row_bytes * height
        self.served = 0

    # ......................................................................... TIFF header
    def _header(self, declare_nodata: bool, vertical_epsg: int | None) -> bytes:
        keys = [(1024, 0, 1, 1), (1025, 0, 1, 1), (3072, 0, 1, EPSG)]
        if vertical_epsg:
            keys += [(4096, 0, 1, int(vertical_epsg)), (4099, 0, 1, 9001)]
        geokeys = [1, 1, 0, len(keys)] + [v for k in keys for v in k]
        nodata = (f"{float(self.fill):g}".encode() + b"\0") if declare_nodata else None
        # tag, type, count, payload (int for an inline SHORT/LONG; bytes for data stored after the IFD)
        entries = [(256, 4, 1, self.w), (257, 4, 1, self.h), (258, 3, 1, 32), (259, 3, 1, 1), (262, 3, 1, 1),
                   (273, 4, self.h, None), (277, 3, 1, 1), (278, 4, 1, 1), (279, 4, self.h, None), (284, 3, 1, 1),
                   (339, 3, 1, 3),
                   (33550, 12, 3, struct.pack("<3d", self.res, self.res, 0.0)),
                   (33922, 12, 6, struct.pack("<6d", 0.0, 0.0, 0.0, self.x0, self.top, 0.0)),
                   (34735, 3, len(geokeys), struct.pack(f"<{len(geokeys)}H", *geokeys))]
        if nodata:
            entries.append((42113, 2, len(nodata), nodata))
        ifd_size = 2 + 12 * len(entries) + 4
        extra_at = 8 + ifd_size
        offsets_at, counts_at = extra_at, extra_at + 4 * self.h
        blobs_at = counts_at + 4 * self.h
        blobs = b""
        placed: dict[int, int] = {}
        for tag, _t, _n, payload in entries:
            if isinstance(payload, bytes):
                placed[tag] = blobs_at + len(blobs)
                blobs += payload + (b"\0" if len(payload) % 2 else b"")
        data_start = int(math.ceil((blobs_at + len(blobs)) / 4096.0) * 4096)
        ifd = struct.pack("<H", len(entries))
        for tag, typ, n, payload in entries:
            if tag == 273:
                val = offsets_at
            elif tag == 279:
                val = counts_at
            elif isinstance(payload, bytes):
                val = placed[tag]
            elif typ == 3:
                ifd += struct.pack("<HHIHH", tag, typ, n, payload, 0)
                continue
            else:
                val = payload
            ifd += struct.pack("<HHII", tag, typ, n, val)
        ifd += struct.pack("<I", 0)
        offsets = (data_start + np.arange(self.h, dtype=np.int64) * self.row_bytes).astype("<u4").tobytes()
        counts = np.full(self.h, self.row_bytes, dtype="<u4").tobytes()
        head = b"II*\0" + struct.pack("<I", 8) + ifd + offsets + counts + blobs
        return head + b"\0" * (data_start - len(head))

    # ......................................................................... pixels
    def rows(self, r0: int, r1: int) -> np.ndarray:
        """Rows r0..r1 (inclusive) as float32."""
        xs = self.x0 + (np.arange(self.w) + 0.5) * self.res
        ys = self.top - (np.arange(r0, r1 + 1) + 0.5) * self.res
        xx, yy = np.meshgrid(xs, ys)
        z = wl.surface_z(xx, yy) + np.float32(self.offset_m)
        cover = np.zeros(z.shape, bool)
        for cx, cy, r in self.footprints:
            cover |= (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
        return np.where(cover, z, self.fill).astype("<f4")

    def value_at(self, x: float, y: float) -> float | None:
        """The DEM value at a point (None = fill / NoData) - what a correct sample must return."""
        c, r = int((x - self.x0) / self.res), int((self.top - y) / self.res)
        if not (0 <= c < self.w and 0 <= r < self.h):
            return None
        v = float(self.rows(r, r)[0, c])
        return None if v == float(self.fill) else v

    def read(self, start: int, end: int) -> bytes:
        end = min(end, self.size - 1)
        out = bytearray()
        if start < self.data_start:
            out += self.header[start:min(end + 1, self.data_start)]
        pos = max(start, self.data_start)
        if pos <= end:
            r0 = (pos - self.data_start) // self.row_bytes
            r1 = (end - self.data_start) // self.row_bytes
            blob = self.rows(r0, r1).tobytes()
            lo = pos - self.data_start - r0 * self.row_bytes
            out += blob[lo:lo + (end - pos + 1)]
        self.served += len(out)
        return bytes(out)


class VirtualConnector(InMemoryConnector):
    """InMemoryConnector whose values may be VirtualFile objects (served in byte ranges, never whole)."""

    def list_files(self, root):
        saved = self.files
        self.files = {k: (b"virtual:" + k.encode() if isinstance(v, VirtualFile) else v) for k, v in saved.items()}
        try:
            listed = InMemoryConnector.list_files(self, root)
        finally:
            self.files = saved
        out = []
        for f in listed:
            v = saved.get(f.full_path)
            if isinstance(v, VirtualFile):
                f = SourceFile(f.file_id, f.name, f.path, f.mime_type, v.size, f.modified_time,
                               hashlib.md5(f"{f.full_path}:{v.size}".encode()).hexdigest(), "md5")
            out.append(f)
        return out

    def fetch(self, source_file):
        if isinstance(self.files.get(source_file.full_path), VirtualFile):
            raise MemoryError("a large raster must be read in ranges, never whole")
        return super().fetch(source_file)

    def fetch_range(self, source_file, start: int, end: int) -> bytes:
        v = self.files.get(source_file.full_path)
        if isinstance(v, VirtualFile):
            data = v.read(start, end)
            self.range_bytes += len(data)
            self.counters["requests"] += 1
            self.counters["bytes"] += len(data)
            return data
        return super().fetch_range(source_file, start, end)


# ----------------------------------------------------------------------------- small project rasters
def _small(count: int, dtype: str, values, side: int = 64, epsg: int = EPSG, x0: float = wl.X0,
           top: float = TOP, extent: float = 9000.0) -> bytes:
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    prof = dict(driver="GTiff", width=side, height=side, count=count, dtype=dtype, crs=f"EPSG:{epsg}",
                transform=from_origin(x0, top, extent / side, extent / side))
    if count == 3:
        prof["photometric"] = "RGB"
    with MemoryFile() as mf:
        with mf.open(**prof) as ds:
            ds.write(values(side).astype(dtype))
        return mf.read()


def _rgb(s):
    return np.stack([(np.arange(s * s).reshape(s, s) * k) % 251 for k in (1, 3, 7)])


def project_rasters() -> dict[str, bytes]:
    """65 project-folder rasters: 24 orthophoto tiles, 16 FeOx indices, 12 geological maps, 6 hillshades,
    7 unnamed rasters (none of them elevation)."""
    out: dict[str, bytes] = {}
    for i in range(24):
        col, row = i % 6, i // 6
        out[f"05. Drone/Orthophoto tiles/Workload_ortho_tile_{i:02d}.tif"] = _small(
            3, "uint8", _rgb, x0=wl.X0 + 1500 * col, top=TOP - 2236 * row, extent=1500.0)
    rng = np.random.RandomState(51)
    for i in range(16):
        out[f"05. Drone/Raster products/FeOx/Workload_FeOx_index_{i:02d}.tif"] = _small(
            1, "float32", lambda s: rng.rand(1, s, s) * 0.8)
    for i in range(12):
        out[f"05. Drone/Raster products/Geology/Workload_geology_sheet_{i:02d}.tif"] = _small(3, "uint8", _rgb)
    for i in range(6):
        out[f"05. Drone/Products/Workload_hillshade_{i:02d}.tif"] = _small(1, "uint8", lambda s: np.full((1, s, s), 120))
    for i in range(7):
        out[f"08. Misc/Workload_scan_{i:02d}.tif"] = _small(1, "uint8", lambda s: (np.arange(s * s).reshape(1, s, s) % 7))
    return out


def repository(dem: VirtualFile | bytes | None = None, ecw: bool = True) -> dict:
    """Repository root: the project's DEM, its ECW orthophoto (+ .eww / .prj) and two other sites' DEMs."""
    files: dict = {DEM_NAME: dem if dem is not None else VirtualStripedDEM()}
    if ecw:
        stem = ECW_NAME[:-4]
        files[ECW_NAME] = NeverRead(1_380_000_000)
        files[f"{stem}.eww"] = b"0.05\n0\n0\n-0.05\n600000\n5109000\n"
        files[f"{stem}.prj"] = b'PROJCS["WGS 84 / UTM zone 49N"]'
    far = lambda s: np.full((1, s, s), 900.0) + np.arange(s)[None, None, :]  # noqa: E731
    files["OtherSite_UAVLiDAR_DEM_0p5m_EPSG32646_Baltic77.tif"] = _small(1, "float32", far, epsg=32646,
                                                                          x0=400000.0, top=5300000.0)
    files["OtherSite_UAVLiDAR_DEM_20m_EPSG32646_Baltic77.tif"] = _small(1, "float32", far, epsg=32646,
                                                                         x0=400000.0, top=5300000.0)
    return files


def connector(n_holes: int = 72, dem: VirtualFile | bytes | None = None, rasters: dict | None = None,
              ecw: bool = True, files_per_hole: int = 1, rows_per_file: int = 6):
    """Project folder (tables + 65 rasters) + central DEM repository, like the deployed MultiFolderConnector."""
    from ngm3d.dashboard.demo import MultiFolderConnector

    proj_files = {**wl.project_files(n_holes, files_per_hole=files_per_hole, rows_per_file=rows_per_file,
                                     csv_copies=0),
                  **(project_rasters() if rasters is None else rasters)}
    proj = VirtualConnector(wl.FOLDER_ID, wl.NAME, proj_files)
    repo = VirtualConnector(wl.REPO_ID, REPO_NAME, repository(dem, ecw))
    return MultiFolderConnector({wl.FOLDER_ID: proj, wl.REPO_ID: repo})


def raster_count(con) -> int:
    from ngm3d.terrain.classify import is_raster

    n = 0
    for c in con.folders.values() if hasattr(con, "folders") else [con]:
        n += sum(1 for k in c.files if is_raster(SourceFile("x", PurePosixPath(k).name, "", "", 1)))
    return n
