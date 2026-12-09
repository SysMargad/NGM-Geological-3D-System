"""Write the benchmark DEM (SYNTHETIC) to a TEMPORARY path outside the repository.

    python -m tests.bench.make_dem /tmp/ngm-bench/dem.tif [--side 18000]

Default: 18000 x 18000 float32 at 0.5 m, striped, uncompressed, no overviews = about 1.3 GB, the size and
layout of a plain LiDAR DEM export (the hard case: no tiles, no overviews). Never commit the file.
v5.1 default: the production shape - values only over the survey footprints around the collar groups, NoData
elsewhere, and the bounding box offset so that its centre lies between them (`--full-cover`: the v5.0 DEM).
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from tests.fixtures import workload as wl


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--side", type=int, default=18000)
    ap.add_argument("--tiled", action="store_true")
    ap.add_argument("--full-cover", action="store_true", help="values everywhere (the v5.0 benchmark DEM)")
    a = ap.parse_args()
    p = Path(a.path)
    if Path(__file__).resolve().parents[2] in p.resolve().parents:
        raise SystemExit("write the benchmark DEM outside the repository")
    p.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    wl.write_dem(p, side=a.side, tiled=a.tiled, shape=not a.full_cover)
    print(f"benchmark DEM written: {p.stat().st_size / 1e9:.3f} GB, {a.side}x{a.side}, "
          f"{'tiled' if a.tiled else 'striped'}, {'full cover' if a.full_cover else 'survey footprints'}, "
          f"{time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
