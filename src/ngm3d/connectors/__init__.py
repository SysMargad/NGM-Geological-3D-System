from .base import SourceAccessError, SourceConnector
from .memory import InMemoryConnector
from .urls import DriveRef, InvalidSourceURL, parse_drive_url

__all__ = ["SourceAccessError", "SourceConnector", "InMemoryConnector", "DriveRef",
           "InvalidSourceURL", "parse_drive_url", "get_connector"]


def get_connector(source_type: str = "google_drive") -> SourceConnector:
    if source_type == "google_drive":
        from .gdrive import GoogleDriveConnector

        return GoogleDriveConnector.from_env()
    raise ValueError(f"Unknown source type: {source_type}")
