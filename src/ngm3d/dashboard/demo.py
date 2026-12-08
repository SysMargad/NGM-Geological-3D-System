"""Synthetic demo source for the dashboard (no Google access, no real data).

The fixtures are generated in memory by tests/fixtures/synthetic.py and are available only
in a source checkout; the production container does not include them.
"""

from __future__ import annotations

from ..connectors.base import SourceAccessError, SourceConnector
from ..connectors.memory import InMemoryConnector
from ..connectors.urls import InvalidSourceURL, parse_drive_url
from ..models import SourceFile, SourceRoot


class MultiFolderConnector(SourceConnector):
    """Routes each Drive link to one of several in-memory folders by folder ID."""

    source_type = "memory_fixture"

    def __init__(self, folders: dict[str, InMemoryConnector]):
        self.folders = folders
        self._by_file: dict[str, InMemoryConnector] = {}

    def _for(self, url: str) -> InMemoryConnector:
        try:
            ref = parse_drive_url(url)
        except InvalidSourceURL as exc:
            raise SourceAccessError("INVALID_URL", str(exc)) from None
        con = self.folders.get(ref.id)
        if con is None:
            raise SourceAccessError("NOT_FOUND", "Demo mode reads only the synthetic demo folders listed on the "
                                                 "start screen (no Google Drive access).")
        return con

    def resolve(self, url: str) -> SourceRoot:
        return self._for(url).resolve(url)

    def folder_ancestors(self, root: SourceRoot, levels: int = 3) -> list[str]:
        con = self.folders.get(root.id)
        return con.folder_ancestors(root, levels) if con is not None else []

    def list_tree(self, root: SourceRoot, *a, **k):
        files = self.folders[root.id].list_tree(root, *a, **k)
        for f in files:
            self._by_file[f.file_id] = self.folders[root.id]
        return files

    def list_files(self, root: SourceRoot) -> list[SourceFile]:
        con = self.folders[root.id]
        files = con.list_files(root)
        for f in files:
            self._by_file[f.file_id] = con
        return files

    def _owner(self, source_file: SourceFile) -> InMemoryConnector:
        """The folder holding a file - also for a file listed by an earlier connector of the same
        session (a terrain retry builds a new connector and reads files listed before)."""
        con = self._by_file.get(source_file.file_id)
        if con is None:
            key = source_file.full_path
            con = next((c for c in self.folders.values() if key in c.files or key + ".gsheet" in c.files), None)
            if con is None:
                raise SourceAccessError("NOT_FOUND", "file not found in the demo folders")
            self._by_file[source_file.file_id] = con
        return con

    def fetch(self, source_file: SourceFile) -> bytes:
        return self._owner(source_file).fetch(source_file)

    def fetch_range(self, source_file: SourceFile, start: int, end: int) -> bytes:
        return self._owner(source_file).fetch_range(source_file, start, end)


def _fixtures():
    try:
        from tests.fixtures import synthetic as syn
    except ImportError as exc:  # pragma: no cover - production image has no test fixtures
        raise RuntimeError("Demo mode needs the source checkout (tests/fixtures/synthetic.py).") from exc
    return syn


def demo_sources() -> list[dict[str, str]]:
    syn = _fixtures()
    return [{"name": syn.ALPHA_NAME, "url": syn.ALPHA_URL}, {"name": syn.BETA_NAME, "url": syn.BETA_URL}]


def demo_connector() -> MultiFolderConnector:
    syn = _fixtures()
    return MultiFolderConnector({
        syn.ALPHA_FOLDER_ID: InMemoryConnector(syn.ALPHA_FOLDER_ID, syn.ALPHA_NAME, syn.alpha_files()),
        syn.BETA_FOLDER_ID: InMemoryConnector(syn.BETA_FOLDER_ID, syn.BETA_NAME, syn.beta_files()),
    })
