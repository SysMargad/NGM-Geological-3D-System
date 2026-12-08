"""Serve the dashboard with the SYNTHETIC production-scale workload, for the v4.8 memory benchmark.

Run inside the deployment image (CI job `memory`: `docker run --memory=512m`, tests mounted read-only):

    python -m tests.bench.serve_workload --port 8080 --dem /bench/dem.tif --read-budget 60

The server is the production server (same code, threads, memory watch and budgets) in demo mode: no
sign-in, no Google request. Its connector serves the workload project (75 holes, ~160 table files,
15,300 pXRF readings x 56 elements, collar table without a stated CRS) and a central DEM repository
holding one large DEM file, read in byte ranges like Google Drive serves it - never whole.

`--read-budget` shortens the table-reading stage so the import ends PARTIAL and the rest is read with
Continue processing, as in the production run. Nothing is written; all values are synthetic.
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
    ap.add_argument("--read-budget", type=float, default=None, help="stage B budget in seconds")
    ap.add_argument("--holes", type=int, default=75)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from ngm3d import config
    from tests.fixtures import workload as wl

    os.environ["NGM_DEM_REPOSITORY_URLS"] = wl.REPO_URL
    if a.read_budget:  # the cached configuration is what every StageClock reads
        cfg = config._load("system", str(config.config_dir()))
        cfg["stages"]["read_tables"]["budget_s"] = a.read_budget
    t0 = time.time()
    dem = Path(a.dem) if a.dem else wl.dem_bytes(a.dem_side)
    con = wl.connector(dem, n_holes=a.holes)
    logging.getLogger("bench").info("workload ready seconds=%.1f dem=%s", time.time() - t0,
                                    "file" if a.dem else "memory")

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
