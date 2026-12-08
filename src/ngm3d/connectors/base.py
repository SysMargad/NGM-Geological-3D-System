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

    def resolve_more(self, url: str) -> SourceRoot:
        """Resolve a second, configured folder (e.g. a central DEM repository) during a run without
        resetting the run's state (caches, resource keys, counters)."""
        return self.resolve(url)

    def folder_ancestors(self, root: SourceRoot, levels: int = 3) -> list[str]:
        """Names of the folders above the linked folder, nearest first (metadata only; a parent the
        account cannot see ends the list). Used to recognise the project's name."""
        return []

    def metrics(self) -> dict:
        """Request counters of this connector (requests, downloads, bytes, wait times) for the
        per-stage performance report. Counts only - no names or IDs."""
        return {}

    # ------------------------------------------------------------------ folder view (generic)
    def _folder_index(self, root: SourceRoot) -> dict[str, tuple[set[str], list[SourceFile]]]:
        """path -> (sub-folder names, files) built from one recursive listing (small sources only)."""
        index: dict[str, tuple[set[str], list[SourceFile]]] = {"": (set(), [])}
        for f in self.list_files(root):
            parts = [p for p in f.path.split("/") if p]
            for i in range(len(parts)):
                parent = "/".join(parts[:i])
                index.setdefault(parent, (set(), []))[0].add(parts[i])
                index.setdefault("/".join(parts[:i + 1]), (set(), []))
            index.setdefault(f.path, (set(), []))[1].append(f)
        return index

    def folder_key(self, root: SourceRoot, path: str) -> str:
        return root.id if not path else "path:" + path

    def list_folder(self, root: SourceRoot, folder_id: str, path: str) -> dict:
        """One folder's direct children: {"folders": [(id, name)], "files": [SourceFile], "media": n}.
        Connectors for large trees override this with a single listing request."""
        subs, files = self._folder_index(root).get(path, (set(), []))
        return {"folders": [(self.folder_key(root, f"{path}/{n}".strip("/")), n) for n in sorted(subs)],
                "files": list(files), "media": 0}

    def list_tree(self, root: SourceRoot, accept: Callable[[SourceFile], bool],
                  descend: Callable[[str], bool] | None = None, stats: dict | None = None,
                  progress: Callable[[int, int], None] | None = None, scope=None,
                  starts: list[tuple[str, str, int]] | None = None, stop: Callable[[], bool] | None = None,
                  media_cutoff: bool = False) -> list[SourceFile]:
        """Recursive listing restricted to the files `accept` keeps, without entering folders for
        which `descend(folder_path)` is false. With a `scope` (discovery.scope.ScanScope), the
        scope decides instead: which folders are entered, each folder's priority tier, which
        files are kept (other acquisition folders keep only relevant files) and which folders
        are deferred to a later stage (`scope.defer`, recorded in stats['deferred']).
        `starts` [(folder id, path, tier)] lists only those sub-trees. `stop()` true: the listing
        ends and the folders not listed are reported (stats['unlisted_paths'], never as empty).
        Connectors for large trees override this."""
        if scope is not None:
            descend = scope.descend
        files = self.list_files(root)
        folders: set[str] = set()
        for f in files:
            parts = [p for p in f.path.split("/") if p]
            folders.update("/".join(parts[:i + 1]) for i in range(len(parts)))
        start_paths = None if starts is None else {p: t for _, p, t in starts}

        def under_start(path: str) -> str | None:
            if start_paths is None:
                return ""
            best = None
            for sp in start_paths:
                if path == sp or path.startswith(sp + "/") or sp == "":
                    if best is None or len(sp) > len(best):
                        best = sp
            return best
        tiers: dict[str, int] = {}
        if start_paths is None:
            tiers[""] = scope.tier(root.name, None) if scope is not None else 1
        else:
            tiers.update(start_paths)
        blocked: set[str] = set()
        deferred: list[dict] = []
        for d in sorted(folders, key=lambda x: x.count("/")):
            sp = under_start(d)
            if sp is None or d in tiers:
                continue
            parent = d.rsplit("/", 1)[0] if "/" in d else ""
            if any(parent == b or parent.startswith(b + "/") for b in blocked):
                continue
            name = d.rsplit("/", 1)[-1]
            if descend is not None and not descend(d):
                blocked.add(d)
                continue
            ptier = tiers.get(parent, 1)
            if scope is not None and getattr(scope, "defer", None) and scope.defer(name, d, ptier):
                blocked.add(d)
                deferred.append({"id": self.folder_key(root, d), "path": d})
                continue
            tiers[d] = scope.tier(name, ptier) if scope is not None else 1

        def inside_blocked(path: str) -> bool:
            return any(path == b or path.startswith(b + "/") for b in blocked)
        in_scope = [f for f in files if under_start(f.path) is not None]
        keep = (lambda f: scope.keep(f, tiers.get(f.path, 1))) if scope is not None else accept
        visible = [f for f in in_scope if not inside_blocked(f.path)]
        out = [f for f in visible if keep(f)]
        listed = [d for d in tiers if d and (start_paths is None or d not in start_paths)]
        if stats is not None:
            not_relevant = [f for f in visible if f not in out and accept(f)] if scope is not None else []
            skipped = [b for b in blocked if b not in {x["path"] for x in deferred}]
            stats["paths"] = sorted(listed) + [f.full_path for f in visible if f not in out]
            stats.update(folders=(1 if start_paths is None else len(start_paths)) + len(listed),
                         items=len(in_scope), kept=len(out), skipped_folders=len(skipped), shortcuts=0,
                         not_relevant=len(not_relevant), other_skipped=[f.full_path for f in not_relevant][:200],
                         duplicates=0, duplicate_paths=[], access_issues=[], listing_mode=None,
                         file_tiers={f.file_id: tiers.get(f.path, 1) for f in out},
                         folders_by_tier=[sum(1 for d, t in tiers.items() if t == k) for k in (0, 1, 2)],
                         deferred=deferred, media_skipped=0, folders_not_listed=0, unlisted_paths=[],
                         photo_folders=[])
        if progress:
            progress(stats["folders"] if stats else 0, len(out))
        return out
