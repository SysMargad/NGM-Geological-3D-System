"""Source connector interface. Connectors are read-only by design: there are no
methods to create, modify, move, rename or delete source files."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

from ..models import SourceFile, SourceRoot


class SourceAccessError(RuntimeError):
    """The source cannot be read (no permission, not found, quota...)."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        # what exactly failed (operation, HTTP status, Google reason, retries, item) - shown to
        # the signed-in user in the diagnostics panel; never logged
        self.detail: dict = dict(detail or {})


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
                  progress: Callable[[int, int], None] | None = None, scope=None) -> list[SourceFile]:
        """Recursive listing restricted to the files `accept` keeps, without entering folders for
        which `descend(folder_path)` is false. With a `scope` (discovery.scope.ScanScope), the
        scope decides instead: which folders are entered, each folder's priority tier, and which
        files are kept (other acquisition folders keep only relevant files). Connectors for large
        trees override this."""
        if scope is not None:
            descend = scope.descend
        files = self.list_files(root)
        folders: set[str] = set()
        for f in files:
            parts = [p for p in f.path.split("/") if p]
            folders.update("/".join(parts[:i + 1]) for i in range(len(parts)))
        blocked = {d for d in folders if descend is not None and not descend(d)}

        def inside_blocked(path: str) -> bool:
            return any(path == b or path.startswith(b + "/") for b in blocked)
        tiers: dict[str, int] = {"": scope.tier(root.name, None) if scope is not None else 1}
        for d in sorted(folders, key=lambda x: x.count("/")):
            parent = d.rsplit("/", 1)[0] if "/" in d else ""
            tiers[d] = scope.tier(d.rsplit("/", 1)[-1], tiers.get(parent, 1)) if scope is not None else 1
        keep = (lambda f: scope.keep(f, tiers.get(f.path, 1))) if scope is not None else accept
        visible = [f for f in files if not inside_blocked(f.path)]
        out = [f for f in visible if keep(f)]
        if stats is not None:
            not_relevant = [f for f in visible if f not in out and accept(f)] if scope is not None else []
            stats["paths"] = sorted(d for d in folders if not inside_blocked(d)) + [
                f.full_path for f in visible if f not in out]
            stats.update(folders=1 + len([d for d in folders if not inside_blocked(d)]), items=len(files),
                         kept=len(out), skipped_folders=len([b for b in blocked if not inside_blocked(b.rsplit("/", 1)[0])
                                                             or "/" not in b]), shortcuts=0,
                         not_relevant=len(not_relevant), other_skipped=[f.full_path for f in not_relevant][:200],
                         duplicates=0, duplicate_paths=[], access_issues=[], listing_mode=None,
                         file_tiers={f.file_id: tiers.get(f.path, 1) for f in out},
                         folders_by_tier=[sum(1 for d, t in tiers.items() if t == k and not inside_blocked(d))
                                          for k in (0, 1, 2)])
        if progress:
            progress(stats["folders"] if stats else 0, len(out))
        return out
