"""Terrain runtime capability: is raster support (rasterio + GDAL) usable in THIS process?

v4.4 reported every failure to import rasterio as "not installed", which hid the real cause (a
missing wheel, a shared library that fails to load, an incompatible NumPy...). `probe()` records
the exact exception class and message (library file names only - no host paths, no data) so the
dashboard, the health endpoint and the logs can say what is wrong.

`smoke()` is the deployment self-test (`python -m ngm3d.cli terrain-check`, run inside the Docker
image in CI): it builds small SYNTHETIC rasters in GDAL's in-memory file system (/vsimem - nothing
is written to disk), then reads them back through the same Drive range-reader path the dashboard
uses for real DEMs and orthophotos: GeoTIFF + COG metadata, CRS, windows, RGB bands, NoData,
overviews and elevation sampling at collars."""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any

_LOCK = threading.Lock()
_STATE: dict[str, Any] | None = None
_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/][^\s:'\"]*[\\/]([^\\/\s:'\"]+)")


def _clean(text: str) -> str:
    """Exception text without directory paths (keeps the library / module file name)."""
    return _PATH.sub(r"\1", str(text))[:300]


def probe(refresh: bool = False) -> dict[str, Any]:
    """Capability of this process (cached). Imports rasterio; never raises."""
    global _STATE
    with _LOCK:
        if _STATE is not None and not refresh:
            return dict(_STATE)
        st: dict[str, Any] = {"rasterio_available": False, "rasterio_version": None, "gdal_version": None,
                              "GTiff_driver": False, "COG_driver": False, "COG_read_support": False,
                              "ECW_read_support": False, "JP2_read_support": False, "terrain_enabled": False,
                              "import_error": None, "checked_at": time.time()}
        try:
            from .. import config

            enabled = bool(config.system().get("terrain", {}).get("enabled", True))
        except Exception:  # configuration problems are reported elsewhere
            enabled = True
        try:
            import rasterio

            st["rasterio_version"] = getattr(rasterio, "__version__", None)
            st["gdal_version"] = getattr(rasterio, "__gdal_version__", None)
            with rasterio.Env() as env:
                drivers = env.drivers()
            st["GTiff_driver"] = "GTiff" in drivers
            st["COG_driver"] = "COG" in drivers
            # a COG is a tiled GeoTIFF with overviews: reading it needs the GTiff driver (+ range reads)
            st["COG_read_support"] = st["GTiff_driver"]
            st["ECW_read_support"] = "ECW" in drivers
            st["JP2_read_support"] = any(d in drivers for d in ("JP2OpenJPEG", "JP2ECW", "JP2KAK", "JPEG2000"))
            st["rasterio_available"] = True
            st["ecw"] = _ecw(st["ECW_read_support"])
        except Exception as exc:  # ImportError, OSError from a shared library, numpy ABI errors...
            st["import_error"] = f"{type(exc).__name__}: {_clean(exc)}"
        st["terrain_enabled"] = bool(enabled and st["rasterio_available"] and st["GTiff_driver"])
        st.setdefault("ecw", _ecw(False))
        _STATE = st
        return dict(st)


# ---------------------------------------------------------------------------------- ECW (v5.2)
ECW_STATUSES = ("ECW_NATIVE_AVAILABLE", "ECW_DECODER_UNAVAILABLE", "ECW_LICENCE_REQUIRED")


def _licence_declared() -> bool:
    """The operator states that this deployment holds the Hexagon ECW/JP2 SDK licence needed to decode ECW on a
    server (env NGM_ECW_SERVER_LICENCE=declared). A statement, not a check: it is reported as such."""
    return os.environ.get("NGM_ECW_SERVER_LICENCE", "").strip().lower() in ("declared", "1", "yes", "true")


def _ecw(registered: bool) -> dict[str, Any]:
    """Native ECW decoding in this process. Support is never claimed because a driver NAME is registered:
    decoding is verified by reading a small NON-PROJECT ECW that the authorised SDK deployment provides
    (env NGM_ECW_VERIFY_SAMPLE, a local path inside the image), and server use also needs the declared licence.
    Without all three the status is ECW_DECODER_UNAVAILABLE or ECW_LICENCE_REQUIRED and no ECW is opened."""
    out: dict[str, Any] = {"driver_registered": bool(registered), "decode_verified": False, "verify_detail": "",
                           "licence": "DECLARED_BY_OPERATOR" if _licence_declared() else "NOT_DECLARED",
                           "access_modes": [], "cache_max_mb": _ecw_cache_mb(), "status": "ECW_DECODER_UNAVAILABLE"}
    if not registered:
        out["verify_detail"] = "the ECW driver (ERDAS ECW/JP2 SDK) is not part of this GDAL build"
        return out
    sample = os.environ.get("NGM_ECW_VERIFY_SAMPLE", "").strip()
    if not sample:
        out["verify_detail"] = "driver registered, decoding not verified (no NGM_ECW_VERIFY_SAMPLE configured)"
    else:
        try:
            import rasterio
            from rasterio.windows import Window

            with rasterio.Env(ECW_CACHE_MAXMEM=str(out["cache_max_mb"] * 1048576)), rasterio.open(sample) as ds:
                a = ds.read(window=Window(0, 0, min(16, ds.width), min(16, ds.height)))
                ok = ds.driver == "ECW" and ds.count >= 3 and a.size > 0 and bool(a.any())
            out["decode_verified"] = bool(ok)
            out["verify_detail"] = "sample decoded" if ok else "the sample did not decode to RGB values"
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            out["verify_detail"] = f"sample decoding failed: {type(exc).__name__}: {_clean(exc)}"
    if not out["decode_verified"]:
        return out
    if out["licence"] != "DECLARED_BY_OPERATOR":
        out["status"] = "ECW_LICENCE_REQUIRED"
        return out
    out["status"] = "ECW_NATIVE_AVAILABLE"
    out["access_modes"] = ["drive_range_read", "windowed_decode", "overview_decode"]
    return out


def _ecw_cache_mb() -> int:
    try:
        from .. import config

        return int(config.system().get("terrain", {}).get("ecw_cache_mb", 32))
    except Exception:  # noqa: BLE001
        return 32


def ecw_capability() -> dict[str, Any]:
    """The ECW decoding state of this process (cached with the raster probe)."""
    return dict(probe().get("ecw") or _ecw(False))


_STARTUP: dict[str, Any] | None = None


def in_process() -> dict[str, Any] | None:
    """The in-process probe, if this process has already tried to load raster support."""
    with _LOCK:
        return dict(_STATE) if _STATE is not None else None


def startup() -> dict[str, Any] | None:
    return dict(_STARTUP) if _STARTUP is not None else None


def check_at_startup(timeout: float = 90.0) -> None:
    """Probe raster support in a short-lived child process (same image, same Python), so the health
    endpoint and the log tell at once whether terrain can work - without loading GDAL into the server
    process before a job needs it (memory on the 512 MB instance). Runs in a background thread."""
    import json
    import logging
    import subprocess
    import sys

    global _STARTUP
    log = logging.getLogger("ngm3d.terrain")
    try:
        out = subprocess.run([sys.executable, "-m", "ngm3d.terrain.capability"], capture_output=True,
                             timeout=timeout, check=False)
        lines = [ln for ln in out.stdout.decode("utf-8", "replace").splitlines() if ln.startswith("{")]
        st = json.loads(lines[-1]) if lines else None
        if st is None:
            err = out.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
            st = {"rasterio_available": False, "terrain_enabled": False,
                  "import_error": f"probe process exit={out.returncode}: {_clean(err[0])}"}
    except Exception as exc:
        st = {"rasterio_available": False, "terrain_enabled": False,
              "import_error": f"probe process {type(exc).__name__}: {_clean(exc)}"}
    st["checked_in"] = "startup_subprocess"
    _STARTUP = st
    log.info("terrain capability %s", log_line(st))


def check_at_startup_async() -> None:
    threading.Thread(target=check_at_startup, name="terrain-capability", daemon=True).start()


def unavailable_message(st: dict[str, Any] | None = None) -> str:
    """User-facing reason why terrain cannot be read on this server (empty when it can)."""
    st = st or probe()
    if st["rasterio_available"] and st["GTiff_driver"]:
        return ""
    if not st["rasterio_available"]:
        err = st.get("import_error") or "unknown error"
        if err.startswith("ModuleNotFoundError") and "rasterio" in err:
            return "Raster support (rasterio/GDAL) is not installed on the server."
        return f"Raster support (rasterio/GDAL) is installed but could not be loaded on the server: {err}"
    return "The GeoTIFF driver of GDAL is not available on the server."


def log_line(st: dict[str, Any] | None = None) -> str:
    st = st or probe()
    keys = ("rasterio_available", "rasterio_version", "gdal_version", "GTiff_driver", "COG_driver",
            "COG_read_support", "ECW_read_support", "terrain_enabled")
    s = " ".join(f"{k}={st.get(k)}" for k in keys)
    s += f" ecw_status={(st.get('ecw') or {}).get('status')}"
    if st.get("import_error"):
        s += f" import_error={st['import_error']!r}"
    return s


# ---------------------------------------------------------------------------------- smoke test

def _synthetic(kind: str):
    """Small synthetic rasters (bytes), made in GDAL's memory file system only."""
    import numpy as np
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    w = h = 256
    x0, y1, res = 500000.0, 4500000.0, 2.0
    yy, xx = np.mgrid[0:h, 0:w]
    base = dict(width=w, height=h, transform=from_origin(x0, y1, res, res), crs="EPSG:32648")
    if kind == "dem":  # tiled, deflate, NoData corner, internal overviews
        z = (1000.0 + 0.1 * xx + 0.05 * yy).astype("float32")
        z[:16, :16] = -9999.0
        prof = dict(base, driver="GTiff", count=1, dtype="float32", nodata=-9999.0, tiled=True, blockxsize=128,
                    blockysize=128, compress="deflate")
        with MemoryFile() as mf:
            with mf.open(**prof) as ds:
                ds.write(z[None])
                ds.build_overviews([2, 4])
            return mf.read()
    if kind == "cog":  # COG driver output (falls back to a COG-layout GTiff if the driver is missing)
        z = (1100.0 + 0.2 * xx).astype("float32")
        with MemoryFile() as src:
            with src.open(**dict(base, driver="GTiff", count=1, dtype="float32", nodata=-9999.0)) as ds:
                ds.write(z[None])
            with src.open() as ds:
                with MemoryFile() as out:
                    try:
                        from rasterio.shutil import copy as rio_copy

                        rio_copy(ds, out.name, driver="COG", BLOCKSIZE=128, COMPRESS="DEFLATE",
                                 OVERVIEWS="AUTO")
                    except Exception:
                        from rasterio.shutil import copy as rio_copy

                        rio_copy(ds, out.name, driver="GTiff", tiled=True, blockxsize=128, blockysize=128,
                                 copy_src_overviews=False)
                    return out.read()
    # RGB orthophoto
    img = np.stack([(xx % 256), (yy % 256), np.full_like(xx, 90)]).astype("uint8")
    prof = dict(base, driver="GTiff", count=3, dtype="uint8", tiled=True, blockxsize=128, blockysize=128,
                photometric="RGB", compress="deflate")
    with MemoryFile() as mf:
        with mf.open(**prof) as ds:
            ds.write(img)
            ds.build_overviews([2, 4])
        return mf.read()


def smoke() -> dict[str, Any]:
    """Deployment self-test on synthetic rasters (see module docstring). Returns check -> result."""
    from ..util import memory_mb

    rss0 = memory_mb()[0]
    st = probe(refresh=True)
    out: dict[str, Any] = {"capability": st, "checks": {}, "rss_mb_before_import": rss0}
    checks = out["checks"]
    if not st["rasterio_available"]:
        out["ok"] = False
        return out
    out["rss_mb_after_import"] = memory_mb()[0]
    import numpy as np
    import pandas as pd
    from rasterio.io import MemoryFile
    from rasterio.windows import Window

    def check(name: str, fn) -> None:
        try:
            checks[name] = {"ok": bool(fn()), "detail": None}
        except Exception as exc:
            checks[name] = {"ok": False, "detail": f"{type(exc).__name__}: {_clean(exc)}"}

    dem, cog, ortho = _synthetic("dem"), _synthetic("cog"), _synthetic("ortho")

    def meta():
        with MemoryFile(dem) as mf, mf.open() as ds:
            return ds.driver == "GTiff" and ds.width == 256 and ds.count == 1 and ds.res == (2.0, 2.0)

    def crs():
        with MemoryFile(dem) as mf, mf.open() as ds:
            return ds.crs is not None and ds.crs.to_epsg() == 32648

    def window():
        with MemoryFile(dem) as mf, mf.open() as ds:
            a = ds.read(1, window=Window(128, 128, 64, 64))
            return a.shape == (64, 64) and abs(float(a[0, 0]) - (1000.0 + 12.8 + 6.4)) < 1e-3

    def nodata():
        with MemoryFile(dem) as mf, mf.open() as ds:
            m = ds.read(1, window=Window(0, 0, 32, 32), masked=True)
            return ds.nodata == -9999.0 and bool(m.mask[0, 0]) and not bool(m.mask[31, 31])

    def overviews():
        with MemoryFile(dem) as mf, mf.open() as ds:
            ov = ds.overviews(1)
            small = ds.read(1, out_shape=(64, 64))
            return ov == [2, 4] and small.shape == (64, 64)

    def cog_read():
        with MemoryFile(cog) as mf, mf.open() as ds:
            layout = ds.tags(ns="IMAGE_STRUCTURE").get("LAYOUT")
            ok = ds.block_shapes[0] == (128, 128) and float(ds.read(1, window=Window(10, 0, 1, 1))[0, 0]) == 1102.0
            out["cog_layout"] = layout
            return ok

    def rgb():
        with MemoryFile(ortho) as mf, mf.open() as ds:
            a = ds.read(window=Window(0, 0, 8, 8))
            return ds.count == 3 and a.shape == (3, 8, 8) and int(a[2, 0, 0]) == 90 and len(ds.overviews(1)) == 2

    def drive_path():
        """The production path: Drive range reads -> rasterio opener -> DEM sampling + RGB texture."""
        from ..connectors import InMemoryConnector
        from ..terrain import build_terrain
        from ..terrain.classify import descend_folder, keep_file

        fid = "1SmokeTestFolder000000000000000"
        con = InMemoryConnector(fid, "Smoke", {"dem.tif": dem, "orthomosaic.tif": ortho})
        root = con.resolve(f"https://drive.google.com/drive/folders/{fid}")
        files = con.list_tree(root, keep_file, descend_folder)
        # pixel centres; the measured elevations equal the synthetic surface (vertical check passes)
        collars = pd.DataFrame({"Hole_ID": ["S1", "S3", "S4", "S2"],
                                "Easting": [500101.0, 500201.0, 500301.0, 500301.0],
                                "Northing": [4499899.0, 4499799.0, 4499959.0, 4499799.0],
                                "Elevation": [1007.5, 1015.0, 1016.0, np.nan],
                                "Elevation_Source": ["SURVEY_MEASURED"] * 3 + [None]})
        r = build_terrain(con, files, collars, {"status": "STATED_IN_SOURCE", "epsg": 32648})
        filled = r.filled.get("S2", {}).get("z")
        out["drive_path"] = {"status": r.status, "patches": len(r.patches), "filled": len(r.filled),
                             "dem_derived_z": filled, "range_requests": r.requests, "message": r.message}
        has_rgb = any("rgb" in p for p in r.patches)
        return (r.status in ("READY", "PARTIAL") and r.patches and has_rgb and filled is not None
                and abs(filled - 1020.0) < 0.01)

    for name, fn in (("geotiff_metadata", meta), ("crs", crs), ("raster_window", window), ("nodata", nodata),
                     ("overviews", overviews), ("cog_read", cog_read), ("rgb_bands", rgb),
                     ("drive_range_read_dem_sampling_and_texture", drive_path)):
        check(name, fn)
    out["rss_mb_after"] = memory_mb()[0]
    out["ok"] = all(c["ok"] for c in checks.values())
    return out


if __name__ == "__main__":  # used by check_at_startup(): one JSON line, nothing else
    import json as _json

    print(_json.dumps(probe(), default=str), flush=True)
