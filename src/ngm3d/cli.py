"""Command line entry points.

  serve         the live dashboard (auth mode from NGM_AUTH_MODE; real-data modes cloud only)
  demo          the dashboard with SYNTHETIC fixtures only (works on any computer)
  check-source  verify read-only access to a Drive link (cloud only, service account)
  process       process a Drive link in memory and print COUNTS ONLY (cloud only) - used by the
                real-data integration test; no values, coordinates, hole IDs or files are written
  terrain-check raster support self-test (rasterio/GDAL, GeoTIFF/COG) on synthetic in-memory rasters
  scan-secrets  fail if credentials are found in the repository
  check-repo    fail if data files (spreadsheets, CSV, models, screenshots...) are in the repository
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from .cloud_guard import LocalDataStorageError, require_cloud

SECRET_SCAN_PATTERNS = {
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY-----"),
    "service_account_key": re.compile(r"\"private_key_id\"\s*:\s*\"[0-9a-f]{20,}\""),
    "github_token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    "google_oauth_token": re.compile(r"\bya29\.[A-Za-z0-9_\-]{30,}\b"),
    "google_refresh_token": re.compile(r"\b1//0[A-Za-z0-9_\-]{30,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    "google_oauth_client_secret": re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{20,}\b"),
}
SCAN_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"}
# File types that would hold geological data, processed results, generated models or screenshots.
DATA_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".parquet", ".feather", ".gz", ".zip", ".7z", ".rar",
                   ".asc", ".tif", ".tiff", ".grd", ".dxf", ".dwg", ".shp", ".gpkg", ".db", ".sqlite", ".pkl",
                   ".npz", ".npy", ".png", ".jpg", ".jpeg", ".webp", ".pdf", ".html", ".htm", ".ods"}
DATA_ALLOWED = {"src/ngm3d/dashboard/static/index.html"}  # the template itself (no data)


def _repo_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
        return [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        return [str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*")
                if p.is_file() and not any(part in SCAN_SKIP_DIRS for part in p.relative_to(root).parts)]


def check_repo(root: Path) -> list[str]:
    """Return data-like files tracked in the repository (must be empty)."""
    bad = []
    for rel in _repo_files(root):
        name = rel.lower()
        suffix = Path(name).suffix
        if rel in DATA_ALLOWED:
            continue
        if suffix in DATA_EXTENSIONS or name.endswith(".json.gz"):
            bad.append(rel)
    return bad


def scan_secrets(root: Path) -> list[str]:
    hits = []
    for p in root.rglob("*"):
        if not p.is_file() or any(part in SCAN_SKIP_DIRS for part in p.parts) or p.stat().st_size > 5_000_000:
            continue
        if p.suffix in (".parquet", ".gz", ".png", ".jpg", ".zip", ".xlsx", ".pyc"):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, pat in SECRET_SCAN_PATTERNS.items():
            if pat.search(text):
                hits.append(f"{p.relative_to(root)}: {name}")
    return hits


def _service_account_connector():
    from .connectors import get_connector

    return get_connector("google_drive")


def _holes(text: str | None) -> list[str] | None:
    return [h.strip() for h in (text or "").split(",") if h.strip()] or None


def cmd_check_source(a) -> int:
    require_cloud("access Google Drive")
    from .connectors.base import SourceAccessError

    try:
        con = _service_account_connector()
        root = con.resolve(a.source_url)
        files = con.list_files(root)
    except SourceAccessError as exc:
        print(f"ACCESS FAILED [{exc.code}]: {exc.message}")
        return 1
    print(f"ACCESS OK: {root.kind}, {len(files)} files listed (read-only)")
    return 0


def cmd_process(a) -> int:
    require_cloud("download and process Google Drive project data")
    from .connectors.base import SourceAccessError
    from .engine import ProcessRequest, process

    mapping = None
    if a.mapping_file:
        import yaml

        mapping = yaml.safe_load(Path(a.mapping_file).read_text(encoding="utf-8"))
    try:
        con = _service_account_connector()
    except SourceAccessError as exc:
        print(json.dumps({"status": "FAILED", "error_code": exc.code}))
        print(f"FAILED [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    res = process(con, ProcessRequest(source_url=a.source_url, holes=_holes(a.holes), mapping=mapping))
    counts = res.counts()
    print(json.dumps(counts, ensure_ascii=False))
    if res.status != "MODEL_READY":
        print(f"{res.status} [{res.error_code}]: {res.message}", file=sys.stderr)
    summary_file = a.summary_file or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        lines = [f"## Real-data processing: {res.status}", "", "Counts only - no values, coordinates, hole IDs "
                 "or files are stored.", "", "| Metric | Value |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in counts.items()]
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    res.release_tables()
    return 0 if res.ok else 1


def cmd_serve(a) -> int:
    from .dashboard.server import serve

    serve(a.host, a.port)
    return 0


def cmd_demo(a) -> int:
    from .dashboard.server import serve

    env = {k: v for k, v in os.environ.items()}
    env["NGM_AUTH_MODE"] = "demo"
    serve(a.host, a.port, env)
    return 0


def cmd_scan_secrets(a) -> int:
    hits = scan_secrets(Path(a.path))
    for h in hits:
        print("POSSIBLE SECRET:", h)
    print("NO SECRETS FOUND" if not hits else f"{len(hits)} possible secret(s)")
    return 0 if not hits else 1


def cmd_check_repo(a) -> int:
    bad = check_repo(Path(a.path))
    for b in bad:
        print("DATA-LIKE FILE IN REPOSITORY:", b)
    print("NO DATA FILES IN REPOSITORY" if not bad else f"{len(bad)} data-like file(s): remove them")
    return 0 if not bad else 1


def cmd_terrain_check(a) -> int:
    """Raster runtime self-test on SYNTHETIC rasters made in memory (used inside the Docker image)."""
    from .terrain.capability import probe, smoke

    out = smoke() if not a.quick else {"capability": probe(), "ok": probe()["terrain_enabled"]}
    print(json.dumps(out, indent=1, default=str))
    return 0 if out.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ngm3d", description="NGM live Google Drive pXRF 3D dashboard")
    sub = p.add_subparsers(dest="cmd", required=True)
    default_port = int(os.environ.get("PORT") or 8050)

    s = sub.add_parser("serve", help="live dashboard (NGM_AUTH_MODE=oauth|service_account|demo)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=default_port)
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("demo", help="dashboard with synthetic demo data only")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=default_port)
    s.set_defaults(func=cmd_demo)

    s = sub.add_parser("check-source", help="verify read-only Drive access (cloud only)")
    s.add_argument("--source-url", required=True)
    s.set_defaults(func=cmd_check_source)

    s = sub.add_parser("process", help="process a Drive link in memory, print counts only (cloud only)")
    s.add_argument("--source-url", required=True)
    s.add_argument("--holes", default="", help="optional hole filter: IDs or globs, comma separated")
    s.add_argument("--mapping-file", default="", help="optional YAML with schema confirmations")
    s.add_argument("--summary-file", default="")
    s.set_defaults(func=cmd_process)

    s = sub.add_parser("terrain-check", help="raster support self-test on synthetic in-memory rasters")
    s.add_argument("--quick", action="store_true", help="capability only (no raster reads)")
    s.set_defaults(func=cmd_terrain_check)

    s = sub.add_parser("scan-secrets", help="fail if credentials are found in the repository")
    s.add_argument("--path", default=".")
    s.set_defaults(func=cmd_scan_secrets)

    s = sub.add_parser("check-repo", help="fail if data files are tracked in the repository")
    s.add_argument("--path", default=".")
    s.set_defaults(func=cmd_check_repo)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except LocalDataStorageError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # configuration problems etc.: no traceback with possible secrets
        from .dashboard.auth import ConfigError

        if isinstance(exc, ConfigError):
            print(f"CONFIGURATION ERROR: {exc}", file=sys.stderr)
            return 3
        raise


if __name__ == "__main__":
    sys.exit(main())
