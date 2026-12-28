"""Google Drive folder as a document source (R1.4).

Reads the files directly inside one shared folder.  Google Docs are exported as
Markdown, so their headings survive; subfolders are not read.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Final

from src.integrations.gdrive.client import DriveFile, GoogleDriveClient

__all__ = ["GDriveContentProvider", "parse_drive_folder"]

_logger = logging.getLogger(__name__)

_GOOGLE_DOC_MIME: Final = "application/vnd.google-apps.document"
_GOOGLE_FOLDER_MIME: Final = "application/vnd.google-apps.folder"
_MAX_FILE_BYTES: Final = 1_048_576  # 1 MiB, the same limit as for GitHub
_FOLDER_RE = re.compile(
    r"^(?:https?://drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|open\?id=))?"
    r"(?P<id>[A-Za-z0-9_-]{10,})(?:[/?#&].*)?$"
)


def parse_drive_folder(value: str) -> str | None:
    """Return the folder id from a Drive folder address or a bare id, else ``None``."""
    match = _FOLDER_RE.match(value.strip())
    return match.group("id") if match else None


class GDriveContentProvider:
    """Read-only ``ContentProvider`` for the files in one Drive folder."""

    def __init__(self, client: GoogleDriveClient, folder_id: str) -> None:
        """Read *folder_id* through *client*; the file list is loaded once."""
        self._client = client
        self._folder_id = folder_id
        self._files: dict[str, DriveFile] | None = None

    def _load(self) -> dict[str, DriveFile]:
        if self._files is None:
            files: dict[str, DriveFile] = {}
            # Sorted by id, so two files with one name keep their paths.
            for file in sorted(self._client.list_folder(self._folder_id), key=lambda f: f.id):
                is_doc = file.mime_type == _GOOGLE_DOC_MIME
                if file.mime_type == _GOOGLE_FOLDER_MIME:
                    continue
                # The size of a Google Doc includes its pictures, which are not exported.
                if not is_doc and (file.size or 0) > _MAX_FILE_BYTES:
                    _logger.warning("Drive file %s is over 1 MiB and was skipped", file.id)
                    continue
                path = file.name
                if is_doc and not path.lower().endswith(".md"):
                    path += ".md"
                if path in files:
                    stem, dot, ext = path.rpartition(".")
                    path = f"{stem} ({file.id}).{ext}" if dot else f"{path} ({file.id})"
                files[path] = file
            self._files = files
        return self._files

    def current_revision(self) -> str:
        """Return a hash that changes when a file is added, edited, renamed or removed."""
        digest = hashlib.sha256()
        for path, file in sorted(self._load().items()):
            digest.update(f"{path}\0{file.id}\0{file.modified_time}\n".encode())
        return digest.hexdigest()[:16]

    def list_paths(self) -> list[str]:
        """Return the sorted file names."""
        return sorted(self._load())

    def web_url(self, path: str) -> str | None:
        """Return the address that opens *path* in Google Drive."""
        file = self._load().get(path)
        if file is None:
            return None
        if file.mime_type == _GOOGLE_DOC_MIME:
            return f"https://docs.google.com/document/d/{file.id}/edit"
        return f"https://drive.google.com/file/d/{file.id}/view"

    def read_file(self, path: str) -> str | None:
        """Return the text of *path*, or ``None`` if there is no such file."""
        file = self._load().get(path)
        if file is None:
            return None
        if file.mime_type == _GOOGLE_DOC_MIME:
            data = self._client.export(file, "text/markdown")
        else:
            data = self._client.download(file)
        return data.decode("utf-8-sig", errors="replace")
