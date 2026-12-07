"""Small shared helpers (time stamps, hashing, secret scrubbing)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from typing import Any

_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\b1//[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\"private_key\"\s*:\s*\"[^\"]+\""),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-~+/=]+"),
    re.compile(r"(?i)\b(authorization|bearer|client_secret|access_token|refresh_token|code_verifier)"
               r"(\s*[:=]\s*|\s+)[A-Za-z0-9._\-~+/]{8,}"),
]


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def short_hash(*parts: Any) -> str:
    return hashlib.sha1("|".join("" if p is None or (isinstance(p, float) and p != p) else str(p)
                                 for p in parts).encode()).hexdigest()[:20]


def fingerprint(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def scrub_secrets(text: str) -> str:
    """Remove credentials from text that may reach a user, a log or an error message."""
    for p in _SECRET_PATTERNS:
        text = p.sub("[REDACTED]", text)
    return text


def memory_mb() -> tuple[float | None, float | None]:
    """(current RSS, peak RSS) of this process in MB on a Linux / cloud host; (None, None) elsewhere."""
    rss = peak = None
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss = round(int(line.split()[1]) / 1024, 1)
                elif line.startswith("VmHWM:"):
                    peak = round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return rss, peak


def release_memory() -> None:
    """Collect garbage and hand freed heap pages back to the OS (glibc), so the memory guard
    sees what a large file really left behind."""
    import gc

    gc.collect()
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass
