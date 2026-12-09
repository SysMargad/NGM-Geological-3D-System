"""Serve the dashboard with the SYNTHETIC production-scale workload, for the v4.8 memory benchmark.

Run inside the deployment image (CI job `memory`: `docker run --memory=512m`, tests mounted read-only):

    python -m tests.bench.serve_workload --port 8080 --read-budget 8 --dem /bench/dem.tif   # v5.0 default
    python -m tests.bench.serve_workload --port 8080 --raster-free --maps-key placeholder     # v4.9 mode

The server is the production server (same code, threads, memory watch and budgets) in demo mode: no
sign-in, no Google request (the server never calls Google Maps; the browser test replaces the Maps
JavaScript API with a stub). Its connector serves the workload project (75 holes, ~160 table files,
15,300 pXRF readings x 56 elements, collar table without a stated CRS, every 6th collar without an elevation).
v5.0 default: a central DEM repository holds one large DEM file, read in byte ranges like Google Drive serves
it - never whole - and the project's drone folder holds an RGB orthophoto GeoTIFF plus an ECW this GDAL build
cannot decode. --raster-free runs the v4.9 mode (no raster read).
v5.1: the project folder also holds 65 unrelated rasters (orthophoto tiles, FeOx indices, geological maps,
hillshades, scans - tests/fixtures/production_shape.py) that must not delay or replace the DEM, and the benchmark
DEM (make_dem) has values only over the survey footprints with NoData at its centre, like a real survey DEM.

`--read-budget` shortens each table-reading batch, so ONE Generate runs several batches automatically (v5.0
coordinator) - as a large production import does. Nothing is written; all values are synthetic.
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--dem", help="benchmark DEM file (tests.bench.make_dem); default: a small DEM in memory")
    ap.add_argument("--dem-side", type=int, default=1500, help="side of the in-memory DEM without --dem")
    ap.add_argument("--dem-shape", action="store_true",
                    help="in-memory DEM: values only over the survey footprints (v5.1 production shape)")
    ap.add_argument("--few-rasters", action="store_true", help="without the 65 unrelated project rasters (v5.0)")
    ap.add_argument("--read-budget", type=float, default=None, help="stage B budget in seconds")
    ap.add_argument("--holes", type=int, default=75)
    ap.add_argument("--legacy-terrain", action="store_true", help="(v4.9 name) raster terrain - the v5.0 default")
    ap.add_argument("--raster-free", action="store_true", help="the v4.9 mode: no DEM / orthophoto read")
    ap.add_argument("--no-ortho", action="store_true", help="no orthophoto / ECW in the project folder")
    ap.add_argument("--cluster-m", type=float, default=None,
                    help="terrain collar-group distance (the workload's three areas become separate terrain "
                         "groups below ~1300 m, so selecting an area loads its terrain automatically)")
    ap.add_argument("--maps-key", default="", help="a PLACEHOLDER Google Maps key: the page runs in map mode "
                                                   "(the browser test serves a stub API; nothing reaches Google)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from ngm3d import config
    from tests.fixtures import workload as wl

    rasters_on = not a.raster_free
    os.environ["NGM_RASTER_TERRAIN"] = "1" if rasters_on else "0"
    os.environ.pop("NGM_LEGACY_RASTER_TERRAIN", None)
    if rasters_on:
        os.environ["NGM_DEM_REPOSITORY_URLS"] = wl.REPO_URL
    else:
        os.environ.pop("NGM_DEM_REPOSITORY_URLS", None)
    if a.maps_key:  # the optional map (v5.0: off unless enabled) - a placeholder key, the browser test stubs the API
        os.environ["NGM_GOOGLE_MAPS_API_KEY"] = a.maps_key
        os.environ["NGM_GOOGLE_MAPS_ENABLED"] = "1"
    cfg = config._load("system", str(config.config_dir()))  # cached: what every StageClock / builder reads
    if a.read_budget:
        cfg["stages"]["read_tables"]["budget_s"] = a.read_budget
    if a.cluster_m:
        cfg["terrain"]["cluster_distance_m"] = a.cluster_m
    t0 = time.time()
    dem = (Path(a.dem) if a.dem else wl.dem_bytes(a.dem_side, shape=a.dem_shape)) if rasters_on else None
    rasters = None
    if rasters_on:
        from tests.fixtures import production_shape as ps

        rasters = {**({} if a.no_ortho else wl.raster_files()), **({} if a.few_rasters else ps.project_rasters())}
    con = wl.connector(dem, n_holes=a.holes, rasters=rasters or None)
    logging.getLogger("bench").info("workload ready seconds=%.1f dem=%s", time.time() - t0,
                                    "none" if dem is None else "file" if a.dem else "memory")

    from ngm3d.dashboard.server import make_server

    srv = make_server(a.host, a.port, {**os.environ, "NGM_AUTH_MODE": "demo"}, connector_factory=lambda s: con)
    srv.app.demo_sources = [{"url": wl.URL, "name": wl.NAME}]
    logging.getLogger("bench").info("serving port=%s", a.port)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
