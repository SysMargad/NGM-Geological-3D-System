"""Source connector interface. Connectors are read-only by design: there are no
methods to create, modify, move, rename or delete source files."""

from __future__ import annotations

from abc import ABC, abstractmethod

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
