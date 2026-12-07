"""Cloud-only enforcement.

Real project data may only be read and processed inside an approved cloud environment
(Google Cloud Run, a GitHub Actions runner, a GitHub Codespace, or an environment the
platform admin marked as approved). On a user's local computer the engine refuses to touch
real project data; only the synthetic demo runs there.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping

from . import config


class LocalDataStorageError(RuntimeError):
    """Raised when an action would put project data on a non-cloud machine."""


def detect_cloud_environment(env: Mapping[str, str] | None = None) -> str | None:
    env = os.environ if env is None else env
    cfg = config.system().get("cloud", {})
    for marker in cfg.get("allowed_env_markers", []):
        if str(env.get(marker, "")).lower() in {"true", "1", "yes"}:
            return marker
    for marker in cfg.get("presence_markers", []):
        if str(env.get(marker, "")).strip():
            return marker
    approved = cfg.get("approved_env_marker")
    if approved and str(env.get(approved, "")).lower() in {"true", "1", "yes"}:
        return approved
    return None


def is_cloud_environment(env: Mapping[str, str] | None = None) -> bool:
    return detect_cloud_environment(env) is not None


def require_cloud(action: str, env: Mapping[str, str] | None = None) -> str:
    """Return the cloud environment name or raise LocalDataStorageError."""
    found = detect_cloud_environment(env)
    if not found:
        raise LocalDataStorageError(
            f"Refusing to {action}: this is not an approved cloud environment. "
            "Real project data is processed only in the cloud deployment (Cloud Run), "
            "GitHub Actions or a GitHub Codespace. Locally, use the synthetic demo "
            "(python -m ngm3d.cli demo).")
    return found


def _force_remove(path: Path) -> None:
    """rmtree that also removes read-only files."""

    def retry(func, p, *_):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # pragma: no cover
        shutil.rmtree(path, onerror=retry)


@contextmanager
def cloud_temp_dir(prefix: str = "ngm3d-") -> Iterator[Path]:
    """Temporary working directory that is always removed (success, error or interruption).

    The engine processes in memory and does not need it today; it exists for parsers that
    may require a real file in the future. In GitHub Actions it lives under RUNNER_TEMP.
    """
    base = os.environ.get("RUNNER_TEMP") or None
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=base))
    try:
        yield path
    finally:
        if path.exists():
            _force_remove(path)
