"""Source connector interface. Connectors are read-only by design: there are no
methods to create, modify, move, rename or delete source files."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from ..models import SourceFile, SourceRoot


class SourceAccessError(RuntimeError):
    """The source cannot be read (no permission, not found, quota...)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class SourceConnector(ABC):
    source_type: str = "abstract"

    @abstractmethod
    def resolve(self, url: str) -> SourceRoot:
        """Validate the link and check read access. Raises SourceAccessError."""

    @abstractmethod
    def list_files(self, root: SourceRoot) -> list[SourceFile]:
        """Recursive listing (all pages, shared drives included). Folders not returned."""

    @abstractmethod
    def fetch(self, source_file: SourceFile) -> bytes:
        """Download one file into memory (Google Sheets exported to XLSX)."""

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        """Bytes start..end (inclusive) of one file, in memory. Large rasters (terrain) are
        read piecewise this way and never downloaded whole."""
        raise SourceAccessError("RANGE_UNSUPPORTED", "This source cannot be read in parts.")

    def list_tree(self, root: SourceRoot, accept: Callable[[SourceFile], bool],
                  descend: Callable[[str], bool] | None = None, stats: dict | None = None,
                  progress: Callable[[int, int], None] | None = None) -> list[SourceFile]:
        """Recursive listing restricted to the files `accept` keeps, without entering folders for
        which `descend(folder_path)` is false. Connectors for large trees override this."""
        files = self.list_files(root)
        folders: set[str] = set()
        for f in files:
            parts = [p for p in f.path.split("/") if p]
            folders.update("/".join(parts[:i + 1]) for i in range(len(parts)))
        blocked = {d for d in folders if descend is not None and not descend(d)}

        def inside_blocked(path: str) -> bool:
            return any(path == b or path.startswith(b + "/") for b in blocked)
        out = [f for f in files if not inside_blocked(f.path) and accept(f)]
        if stats is not None:
            stats["paths"] = sorted(d for d in folders if not inside_blocked(d)) + [
                f.full_path for f in files if not inside_blocked(f.path) and f not in out]
            stats.update(folders=1 + len([d for d in folders if not inside_blocked(d)]), items=len(files),
                         kept=len(out), skipped_folders=len([b for b in blocked if not inside_blocked(b.rsplit("/", 1)[0])
                                                             or "/" not in b]), shortcuts=0)
        if progress:
            progress(stats["folders"] if stats else 0, len(out))
        return out
