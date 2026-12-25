"""SYNTHETIC production-scale workload for the v4.8 memory benchmark. NOT real exploration data.

Comparable in size to a real field season (counts only): about 75 drillholes, 150 pXRF workbooks
plus CSV copies (~160 table files), 15,300 pXRF readings of 56 elements with 3-sigma columns, a
collar table WITHOUT a stated coordinate system (the user confirms the EPSG, as in production) and
a central DEM repository holding one large DEM that covers the collars.

Every value is generated deterministically; hole IDs (WLDH...), folder and file names are fictitious.
The workbooks are generated in memory. The DEM is either generated in memory (`dem_bytes`, small, for
local runs) or written by the benchmark to a temporary file OUTSIDE the repository (`write_dem`, up to
the size of a real 0.5 m LiDAR DEM) and served in byte ranges like Google Drive serves it - a raster
file is never committed.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import numpy as np

from ngm3d.connectors.memory import InMemoryConnector
from ngm3d.models import SourceFile

from .synthetic import csv_bytes, xlsx

FOLDER_ID = "1FixtureWorkloadFolder00000000"
REPO_ID = "1FixtureWorkloadDemRepo0000000"
URL = f"https://drive.google.com/drive/folders/{FOLDER_ID}"
REPO_URL = f"https://drive.google.com/drive/folders/{REPO_ID}"
NAME = "Fixture Workload 2026"
EPSG = 32649
DEM_NAME = "Fixture_Workload_LiDAR_DEM_0p5m_EPSG32649.tif"

# 56 analytes (a typical 3-beam geochemistry method reports about this many)
ELEMENTS = ["Mg", "Al", "Si", "P", "S", "Cl", "K", "Ca", "Sc", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu",
            "Zn", "Ga", "Ge", "As", "Se", "Br", "Rb", "Sr", "Y", "Zr", "Nb", "Mo", "Ru", "Rh", "Pd", "Ag", "Cd",
            "In", "Sn", "Sb", "Te", "I", "Cs", "Ba", "La", "Ce", "Pr", "Nd", "Hf", "Ta", "W", "Re", "Pt", "Au",
            "Hg", "Tl", "Pb", "Bi", "Th"]
assert len(ELEMENTS) == 56

# DEM extent (zone 49N): the collars lie inside, with margin
X0, Y1 = 600000.0, 5106000.0
EXTENT_M = 9000.0
# v5.1 production shape: a survey DEM has values only over the flown footprints (NoData elsewhere) and its
# bounding box is offset so that its centre lies between them (the case a central-window check missed)
FOOTPRINT_M = 1000.0
SHAPE_TOP = Y1 + 3000.0
CLUSTERS = [(X0 + 2000 + 2500 * k, Y1 - 2500 - 1800 * (k % 2)) for k in range(3)]  # holes(): three areas


def in_footprint(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """True inside a flown survey footprint (a square of FOOTPRINT_M around each collar group)."""
    out = np.zeros(np.broadcast(x, y).shape, bool)
    for cx, cy in CLUSTERS:
        out |= (np.abs(x - cx) <= FOOTPRINT_M) & (np.abs(y - cy) <= FOOTPRINT_M)
    return out


def surface_z(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Smooth synthetic terrain; measured collar elevations are taken from it (vertical check passes)."""
    return (1250.0 + 40.0 * np.sin((x - X0) / 900.0) + 25.0 * np.cos((y - Y1) / 650.0)
            + 0.004 * (x - X0)).astype("float32")


def holes(n: int = 75) -> dict[str, tuple[float, float, float | None, float, float, float]]:
    """hole -> (E, N, RL or None, azimuth, dip, EOH); every 6th hole has no RL (DEM-derived later)."""
    rng = np.random.RandomState(4808)
    out = {}
    for i in range(n):
        cluster = i % 3  # three collar groups (areas)
        cx, cy = X0 + 2000 + 2500 * cluster, Y1 - 2500 - 1800 * (cluster % 2)
        e, nn = cx + float(rng.uniform(-600, 600)), cy + float(rng.uniform(-600, 600))
        z = float(surface_z(np.array([e]), np.array([nn]))[0])
        out[f"WLDH26{i + 1:02d}"] = (round(e, 2), round(nn, 2), None if i % 6 == 5 else round(z, 2),
                                     float((i * 37) % 360), -60.0 - (i % 3) * 5, 210.0)
    return out


AREAS = ("1. North Zone", "2. Central Zone", "3. South Zone")


def _rows(hole: str, depths, rng, start_index: int) -> list[list]:
    header = ["Instrument Serial Num", "Test Index", "Date", "Time", "Method Name", "Test Label", "Units"]
    for el in ELEMENTS:
        header += [f"{el} Concentration", f"{el} +/- 3 Sigma"]
    base = {el: 10 ** (1 + (k % 5)) for k, el in enumerate(ELEMENTS)}
    rows = [header]
    for j, d in enumerate(depths):
        idx = start_index + j
        row = ["840999", idx, "2026-09-20", f"{8 + (idx // 60) % 10:02d}:{idx % 60:02d}:00", "GeoChem (3 beam)",
               f"{hole}_{d:g}", "ppm"]
        vals = rng.lognormal(0.0, 0.4, len(ELEMENTS))
        lod = rng.rand(len(ELEMENTS)) < 0.12
        for k, el in enumerate(ELEMENTS):
            if lod[k]:
                row += ["<LOD", None]
            else:
                v = round(float(base[el] * vals[k]), 2)
                row += [v, round(v * 0.04, 3)]
        rows.append(row)
    return rows


# ----------------------------------------------------------------------------- v5.3 geological logs
LITH_UNITS = [("GD", "Granodiorite"), ("DIO", "Diorite"), ("SK", "Skarn"), ("RHY", "Rhyolite"),
              ("LS", "Limestone (marbleised)"), ("BX", "Breccia")]


def log_intervals(hole: str, eoh: float, seed: int) -> list[tuple[float, float, str, str, int]]:
    """Synthetic interval log (From, To, code, rock, unit): cover, then 2-4 rock units, split into core-box
    rows of ~3.5 m at the unit contacts. Deterministic per hole; invented, not real geology."""
    rng = np.random.RandomState(seed)
    cover = round(float(rng.uniform(4, 12)), 1)
    n_units = int(rng.randint(2, 5))
    cuts = sorted(round(float(x), 1) for x in rng.uniform(cover + 10, eoh - 10, n_units - 1))
    bounds = [0.0, cover] + cuts + [float(eoh)]
    units = [("SL", "Sand (cover)")] + [LITH_UNITS[int(k)] for k in rng.choice(len(LITH_UNITS), n_units)]
    out = []
    for u, ((a, b), (code, rock)) in enumerate(zip(zip(bounds[:-1], bounds[1:]), units), start=1):
        d = a
        while d < b - 1e-6:
            e = min(b, round(d + 3.5, 2))
            out.append((round(d, 2), round(e, 2), code, rock, u))
            d = e
    return out


def geology_log(hole: str, eoh: float, seed: int, layout: str = "A",
                intervals: list | None = None) -> bytes:
    """A geological log workbook shaped like real transcribed logs: a title block above the header, an
    "Interval log" sheet with intensity columns whose names look like element symbols (Cl, Mo, Li), and
    sibling From/To sheets (lithological units, drilling runs, structures) that are NOT the interval log."""
    iv = intervals if intervals is not None else log_intervals(hole, eoh, seed)
    rng = np.random.RandomState(seed + 1)
    units: dict[int, list] = {}
    for a, b, code, rock, u in iv:
        units.setdefault(u, [a, b, code, rock])[1] = b
    summary = [[f"Geological core log - {hole} - SYNTHETIC FIXTURE, not real data"], [],
               ["Hole information"], ["Drill hole", hole], ["Total depth (m)", eoh], ["Core size", "HQ"]]
    if layout == "A":
        log = [[f"Geological core log - {hole} (synthetic)"],
               ["From (m)", "To (m)", "Length (m)", "Core box", "Code", "Lithology", "Unit", "Silica (sil)",
                "Chlorite (chl)", "Pyrite (py)", "Molybdenite (mo)", "Description (transcribed from the field log)",
                "Remarks / to check"]]
        for k, (a, b, code, rock, u) in enumerate(iv):
            log.append([a, b, round(b - a, 2), k + 1, code, rock, u, int(rng.randint(0, 3)), int(rng.randint(0, 3)),
                        int(rng.randint(0, 3)), int(rng.randint(0, 2)),
                        f"{rock}, fractured; synthetic description {k + 1}." if k % 3 == 0 else None, None])
        log.append([None, None, None, None, "Total"])
        sheets = {"Summary": summary, "Interval log": log,
                  "Units": [["Unit", "From (m)", "To (m)", "Length (m)", "Code", "Lithology", "Intervals",
                             "Description"]] + [[u, a, b, round(b - a, 2), c, r, 1, f"unit {u}"]
                                                for u, (a, b, c, r) in units.items()],
                  "Structures": [["From (m)", "To (m)", "Feature", "Angle (°)", "Lithology code", "Remarks"]]
                  + [[round(float(x), 1), None, "Fault", 45, iv[0][2], "fault"] for x in rng.uniform(5, eoh, 6)]}
    else:
        log = [[f"{hole} - geological interval log (synthetic)"], ["Intervals = core boxes split at contacts."],
               [None] * 9 + ["Lith", "Lith", "Alt", "Alt", "Min", "Min", "Min", None],
               ["From (m)", "To (m)", "Thick (m)", "Code", "Field code", "Rock", "Unit", "Box (mid)", "Sheet", "Wth",
                "Ox", "Sil", "Chl", "Py", "Mo", "Li", "Description (logger notes)"]]
        for k, (a, b, code, rock, u) in enumerate(iv):
            log.append([f"{a:.2f}", f"{b:.2f}", f"{b - a:.2f}", code, code.title(), rock, u, k + 1, 1 + k // 20,
                        *[int(x) for x in rng.randint(0, 3, 7)], f"{rock} with Qz-Ca micro-veins (synthetic)."])
        log.append([None, "Total", f"{eoh:.2f}"])
        runs = [["Run", "From (m)", "To (m)", "RQD (cm)", "RQD %", "Rock (mid-run)"]]
        d, r = 0.0, 1
        while d < eoh:
            e = min(eoh, d + 3.0)
            mid = next((c for a, b, c, _r, _u in iv if a <= (d + e) / 2 <= b), iv[-1][2])
            runs.append([r, round(d, 2), round(e, 2), 150, "50%", mid])
            d, r = e, r + 1
        sheets = {"Summary": summary, "Interval log": log,
                  "Units": [["Unit", "From (m)", "To (m)", "Thick (m)", "Code", "Field code", "Rock", "Summary"]]
                  + [[u, a, b, round(b - a, 2), c, c.title(), rr, "unit"] for u, (a, b, c, rr) in units.items()],
                  "Runs": runs,
                  "Rocks": [["Code", "Rock", "Units", "Thickness (m)"]]
                  + [[c, rr, 1, round(b - a, 2)] for u, (a, b, c, rr) in units.items()]}
    return xlsx(sheets)


def log_holes(n_holes: int = 75) -> list[str]:
    """Holes with a geological log in the workload: every fourth hole, in all three areas (logs exist for
    part of a project)."""
    return [h for i, h in enumerate(holes(n_holes)) if i % 4 == 0]


def project_files(n_holes: int = 75, files_per_hole: int = 2, rows_per_file: int = 102,
                  csv_copies: int = 10, logs: bool = True, ip: bool = True) -> dict[str, bytes]:
    """~160 table files: collar, survey, two pXRF workbooks per hole and some CSV copies of workbooks
    (equivalent exports, read once). 75 x 2 x 102 = 15,300 readings x 56 elements."""
    rng = np.random.RandomState(26)
    hs = holes(n_holes)
    files: dict[str, bytes] = {}
    collar = [["SYNTHETIC FIXTURE - not real data"], [],
              ["Hole ID", "Easting", "Northing", "RL", "Azimuth", "Dip", "EOH"]]
    collar += [[h, e, n, z, az, dp, eoh] for h, (e, n, z, az, dp, eoh) in hs.items()]
    files["01. Collar/Workload_Collar_2026.xlsx"] = xlsx({"Collar": collar})
    survey = [["HoleID", "Depth", "Azimuth", "Dip"]]
    for h, (_e, _n, _z, az, dp, eoh) in hs.items():
        survey += [[h, d, az + d / 100.0, dp + d / 200.0] for d in range(0, int(eoh) + 1, 30)]
    files["02. Survey/Workload_Downhole_Survey_2026.xlsx"] = xlsx({"Survey": survey})
    idx = 1
    copies = 0
    for i, h in enumerate(hs):
        area = AREAS[i % 3]
        for k in range(files_per_hole):
            d0 = k * rows_per_file + 1
            rows = _rows(h, range(d0, d0 + rows_per_file), rng, idx)
            idx += rows_per_file
            name = f"{h}_pXRF_Vanta_({d0 - 1}-{d0 + rows_per_file - 1}m)"
            files[f"{area}/{h}/10. pXRF/{name}.xlsx"] = xlsx({"Results": rows})
            if copies < csv_copies and k == 0 and i % 7 == 0:
                files[f"{area}/{h}/10. pXRF/{name}.csv"] = csv_bytes(rows)
                copies += 1
        if logs and i % 4 == 0:  # v5.3: geological logs (two layouts; one hole with an older revision too)
            eoh = hs[h][5]
            d = f"{area}/{h}/04. Geological Logging"
            if i == 8:
                old = [(a, b, "DIO", "Diorite", 1) for a, b, *_ in log_intervals(h, eoh, 100 + i)[:5]]
                files[f"{d}/{h}_Geological_Log_Rev1.xlsx"] = geology_log(h, eoh, 100 + i, "A", intervals=old)
                files[f"{d}/{h}_Geological_Log_Rev2.xlsx"] = geology_log(h, eoh, 100 + i, "A")
            else:
                files[f"{d}/{h}_Geological_Log.xlsx"] = geology_log(h, eoh, 100 + i, "A" if i % 2 == 0 else "B")
            files[f"{d}/{h}_Geological_Log.pdf"] = b"%PDF-1.4 synthetic"
    if ip:  # v5.4: IP 3D inversion grids in a geophysics folder
        files.update(ip_files())
    return files


# ----------------------------------------------------------------------------- v5.4 IP 3D inversion grids
IP_BASE = ("06. Geophysics/6.2 IP & Resistivity/03. Validated Data & Deliverables/Fixture_IP_Inversion_Results_v1"
           "/Fixture_IP_Inversion_Results/03_Areas")
IP_DIR = f"{IP_BASE}/Fixture North/03_3D/North A/model"  # nine levels below the geophysics folder
IP_NAME = "Fixture_North_3D_A_grid_25x25x5m.csv"
IP_FAR_DIR = f"{IP_BASE}/Fixture Far/03_3D/Far A/model"
IP_FAR_NAME = "Fixture_Far_3D_A_grid_25x25x5m.csv"
IP_DECOY = f"{IP_BASE}/Fixture North/02_2D/Fixture_L1_section_grid_A_B_DOI_targets.csv"
IP_HEADER = ("E_utm,N_utm,depth_m,elev_m,log10_rho,eta_mVV,in_lateral_mask,DOI_ip_m,DOI_dc_m,inside_DOI_ip,"
             "inside_DOI_dc,body_main,body_separated")
IP_HALF_M = 600.0  # half width of the grid around the first collar group
IP_DEPTHS = 24  # 5 m cells: 0-115 m below surface
IP_BODY = (CLUSTERS[0][0] + 150.0, CLUSTERS[0][1] - 100.0, 60.0)  # chargeable body centre (E, N, depth)


def ip_grid_csv(cx: float | None = None, cy: float | None = None, half: float = IP_HALF_M,
                depths: int = IP_DEPTHS) -> bytes:
    """A surface-following 3D inversion grid (25 x 25 m plan cells, 5 m depth cells) shaped like a real export:
    lateral mask (a circle), depth of investigation shallower towards the edge, one chargeable / conductive
    body. Elevation = synthetic surface - depth, so elevations are NOT on a regular vertical mesh."""
    cx = CLUSTERS[0][0] if cx is None else cx
    cy = CLUSTERS[0][1] if cy is None else cy
    xs = np.arange(cx - half, cx + half + 1, 25.0)
    ys = np.arange(cy - half, cy + half + 1, 25.0)
    dz = np.arange(depths) * 5.0 + 2.5
    E, N, D = np.meshgrid(xs, ys, dz, indexing="ij")
    E, N, D = E.ravel(), N.ravel(), D.ravel()
    r = np.hypot(E - cx, N - cy)
    lateral = r <= half * 0.9
    doi = 110.0 - 60.0 * np.clip(r / half, 0, 1)
    z = surface_z(E, N) - D
    bx, by, bd = IP_BODY
    body = np.exp(-(((E - bx) / 120.0) ** 2 + ((N - by) / 90.0) ** 2 + ((D - bd) / 25.0) ** 2))
    eta = 4.0 + 2.0 * np.sin(E / 300.0) ** 2 + 26.0 * body
    lrho = 2.6 + 0.3 * np.cos(N / 400.0) - 1.1 * body
    lines = [IP_HEADER]
    tf = np.array(["False", "True"])
    lines += (pd_fmt(E) + "," + pd_fmt(N) + "," + pd_fmt(D) + "," + pd_fmt(z, 2) + "," + pd_fmt(lrho, 4) + ","
              + pd_fmt(eta, 3) + "," + tf[lateral.astype(int)] + "," + pd_fmt(doi, 1) + "," + pd_fmt(doi + 20, 1)
              + "," + tf[(D <= doi).astype(int)] + "," + tf[(D <= doi + 20).astype(int)] + ","
              + tf[(body > 0.5).astype(int)] + "," + tf[(body > 0.7).astype(int)]).tolist()
    return ("\n".join(lines) + "\n").encode()


def pd_fmt(a: np.ndarray, decimals: int = 1) -> np.ndarray:
    return np.char.mod(f"%.{decimals}f", a)


def ip_files() -> dict[str, bytes]:
    """The geophysics folder: one 3D grid at the drillholes, one far away (another area), a 2D section (decoy)."""
    far = ip_grid_csv(CLUSTERS[0][0] + 40000.0, CLUSTERS[0][1] + 40000.0, half=100.0, depths=4)
    decoy = (IP_HEADER + "\n" + "602000.0,5103500.0,2.5,1290.00,2.5000,5.000,True,80.0,100.0,True,True,False,False\n"
             ).encode()
    return {f"{IP_DIR}/{IP_NAME}": _ip_main(), f"{IP_FAR_DIR}/{IP_FAR_NAME}": far, IP_DECOY: decoy}


_IP_CACHE: dict[str, bytes] = {}


def _ip_main() -> bytes:
    if "main" not in _IP_CACHE:
        _IP_CACHE["main"] = ip_grid_csv()
    return _IP_CACHE["main"]


def ip_expected() -> dict[str, int]:
    """Cell counts of the main grid computed independently of the reader (for the tests)."""
    xs = np.arange(-IP_HALF_M, IP_HALF_M + 1, 25.0)
    E, N, D = np.meshgrid(xs, xs, np.arange(IP_DEPTHS) * 5.0 + 2.5, indexing="ij")
    r = np.hypot(E, N).ravel()
    D = D.ravel()
    lateral = r <= IP_HALF_M * 0.9
    inside = lateral & (D <= 110.0 - 60.0 * np.clip(r / IP_HALF_M, 0, 1))
    return {"rows": int(r.size), "outside_lateral": int((~lateral).sum()), "below_doi": int((lateral & ~inside).sum()),
            "cells": int(inside.sum())}


# ----------------------------------------------------------------------------- DEM
def _profile(side: int, res: float, tiled: bool, top: float = Y1) -> dict:
    from rasterio.transform import from_origin

    prof = dict(driver="GTiff", width=side, height=side, count=1, dtype="float32", nodata=-9999.0,
                crs=f"EPSG:{EPSG}", transform=from_origin(X0, top, res, res))
    if tiled:
        prof.update(tiled=True, blockxsize=256, blockysize=256, compress="deflate", predictor=3)
    else:  # a plain export: strips, no compression, no overviews (the hard case)
        prof.update(tiled=False, blockysize=1)
    return prof


def _fill(ds, side: int, res: float, rows_per_chunk: int = 512, top: float = Y1, footprints: bool = False) -> None:
    from rasterio.windows import Window

    xs = X0 + (np.arange(side) + 0.5) * res
    for r0 in range(0, side, rows_per_chunk):
        n = min(rows_per_chunk, side - r0)
        ys = top - (np.arange(r0, r0 + n) + 0.5) * res
        xx, yy = np.meshgrid(xs, ys)
        z = surface_z(xx, yy)
        if footprints:
            z[~in_footprint(xx, yy)] = -9999.0
        ds.write(z[None], window=Window(0, r0, side, n))


def dem_bytes(side: int = 3000, tiled: bool = True, overviews: bool = True, shape: bool = False) -> bytes:
    """A small DEM in memory (local runs): EXTENT_M wide, cell EXTENT_M / side. `shape`: the v5.1 production
    shape (values only over the survey footprints, centre between them)."""
    from rasterio.io import MemoryFile

    res = EXTENT_M / side
    top = SHAPE_TOP if shape else Y1
    with MemoryFile() as mf:
        with mf.open(**_profile(side, res, tiled, top)) as ds:
            _fill(ds, side, res, top=top, footprints=shape)
            if overviews:
                ds.build_overviews([4, 16, 64])
        return mf.read()


ORTHO_DIR = "05. Drone/Orthophoto 2026"
ORTHO_NAME = "Workload_Orthomosaic_RGB.tif"
ECW_NAME = "Workload_Orthomosaic.ecw"


def ortho_bytes(side: int = 1500) -> bytes:
    """v5.0: a synthetic RGB orthophoto (tiled GeoTIFF with overviews) over the DEM extent - generated in memory."""
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    res = EXTENT_M / side
    yy, xx = np.mgrid[0:side, 0:side]
    z = surface_z(X0 + (xx + 0.5) * res, Y1 - (yy + 0.5) * res)
    shade = ((z - z.min()) / max(1e-6, float(z.max() - z.min())) * 120).astype("uint8")
    rgb = np.stack([90 + shade, 80 + shade // 2, 60 + (xx % 40).astype("uint8")]).astype("uint8")
    prof = dict(driver="GTiff", width=side, height=side, count=3, dtype="uint8", crs=f"EPSG:{EPSG}",
                transform=from_origin(X0, Y1, res, res), tiled=True, blockxsize=256, blockysize=256,
                compress="deflate", photometric="RGB")
    with MemoryFile() as mf:
        with mf.open(**prof) as ds:
            ds.write(rgb)
            ds.build_overviews([4, 16])
        return mf.read()


def raster_files(ortho: bool = True, ecw: bool = True) -> dict[str, bytes]:
    """v5.0 project-folder rasters: an RGB orthophoto GeoTIFF and an ECW this GDAL build cannot decode."""
    out: dict[str, bytes] = {}
    if ortho:
        out[f"{ORTHO_DIR}/{ORTHO_NAME}"] = ortho_bytes()
    if ecw:
        out[f"{ORTHO_DIR}/{ECW_NAME}"] = b"ECW\x00synthetic placeholder - a proprietary format this GDAL build cannot decode"
    return out


def write_dem(path: str | os.PathLike, side: int = 18000, tiled: bool = False, overviews: bool = False,
              shape: bool = False) -> Path:
    """The benchmark DEM written to a TEMPORARY file outside the repository: default 18000 x 18000
    float32 at 0.5 m = 1.3 GB, striped and without overviews (the hard case of a real LiDAR export).
    `shape` (v5.1): values only over the survey footprints, NoData elsewhere, centre between them."""
    import rasterio

    res = EXTENT_M / side
    top = SHAPE_TOP if shape else Y1
    p = Path(path)
    with rasterio.open(p, "w", **_profile(side, res, tiled, top)) as ds:
        _fill(ds, side, res, top=top, footprints=shape)
        if overviews:
            ds.build_overviews([4, 16, 64])
    return p


class FileBackedConnector(InMemoryConnector):
    """InMemoryConnector whose values may also be file paths: such a file is served in byte ranges
    (like Google Drive range requests) and never read whole into memory."""

    def list_files(self, root):
        saved = self.files  # the base class hashes the bytes: give it the path text for a file
        self.files = {k: (str(v).encode() if isinstance(v, Path) else v) for k, v in saved.items()}
        try:
            listed = InMemoryConnector.list_files(self, root)
        finally:
            self.files = saved
        out = []
        for f in listed:
            data = saved.get(f.full_path)
            if isinstance(data, Path):
                st = data.stat()
                f = SourceFile(f.file_id, f.name, f.path, f.mime_type, st.st_size, f.modified_time,
                               hashlib.md5(f"{data.name}:{st.st_size}".encode()).hexdigest(), "md5")
            out.append(f)
        return out

    def fetch(self, source_file):
        if isinstance(self.files.get(source_file.full_path), Path):
            raise MemoryError("benchmark: a file-backed raster must be read in ranges, never whole")
        return super().fetch(source_file)

    def fetch_range(self, source_file, start: int, end: int) -> bytes:
        data = self.files.get(source_file.full_path)
        if isinstance(data, Path):
            with open(data, "rb") as fh:
                fh.seek(start)
                out = fh.read(end - start + 1)
                if hasattr(os, "posix_fadvise"):  # a Drive download leaves no file cache in the container
                    os.posix_fadvise(fh.fileno(), start, len(out), os.POSIX_FADV_DONTNEED)
            self.range_bytes += len(out)
            self.counters["requests"] += 1
            self.counters["bytes"] += len(out)
            return out
        return super().fetch_range(source_file, start, end)


def connector(dem: bytes | Path | None = None, n_holes: int = 75, rasters: dict[str, bytes] | None = None):
    """Project folder (+ v5.0 drone rasters) + central DEM repository (MultiFolderConnector, like the demo)."""
    from ngm3d.dashboard.demo import MultiFolderConnector

    proj = InMemoryConnector(FOLDER_ID, NAME, {**project_files(n_holes), **(rasters or {})})
    repo_files: dict = {}
    if dem is not None:
        repo_files[f"Fixture Workload/{DEM_NAME}"] = dem
    repo = FileBackedConnector(REPO_ID, "Central DEM Repository (synthetic)", repo_files)
    return MultiFolderConnector({FOLDER_ID: proj, REPO_ID: repo})


def expected_counts(n_holes: int = 75, files_per_hole: int = 2, rows_per_file: int = 102) -> dict[str, int]:
    return {"holes": n_holes, "readings": n_holes * files_per_hole * rows_per_file, "elements": len(ELEMENTS),
            "values_max": n_holes * files_per_hole * rows_per_file * len(ELEMENTS)}
