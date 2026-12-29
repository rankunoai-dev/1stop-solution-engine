"""Google Drive folder, or a single file, as a document source (R1.4).

Reads all files in one shared folder and in the folders inside it.
Google Docs are exported as Markdown, so their headings survive.  Sheets and
Slides are exported as Excel and PowerPoint files and converted like those.
"""

from __future__ import annotations

import hashlib
import re
from typing import Final

from src.core.errors import IntegrationError
from src.integrations.documents.convert import is_too_large, skip_reason, to_markdown
from src.integrations.gdrive.client import (
    GOOGLE_SHEETS_MIME,
    XLSX_MIME,
    DriveFile,
    GoogleDriveClient,
)

__all__ = [
    "GOOGLE_FOLDER_MIME",
    "GDriveContentProvider",
    "is_readable",
    "parse_drive_folder",
    "top_items",
]

GOOGLE_FOLDER_MIME: Final = "application/vnd.google-apps.folder"
_GOOGLE_DOC_MIME: Final = "application/vnd.google-apps.document"
_GOOGLE_SLIDES_MIME: Final = "application/vnd.google-apps.presentation"
_OFFICE_MIME: Final = "application/vnd.openxmlformats-officedocument"
_DOCX_MIME: Final = f"{_OFFICE_MIME}.wordprocessingml.document"
_PPTX_MIME: Final = f"{_OFFICE_MIME}.presentationml.presentation"

# Google file type -> (type to export it as, its name in a docs.google.com address)
_EXPORTS: Final[dict[str, tuple[str, str]]] = {
    _GOOGLE_DOC_MIME: ("text/markdown", "document"),
    GOOGLE_SHEETS_MIME: (XLSX_MIME, "spreadsheets"),
    _GOOGLE_SLIDES_MIME: (_PPTX_MIME, "presentation"),
}
# Google files have no file ending, and an uploaded file can lack one.
_SUFFIXES: Final[dict[str, str]] = {
    _GOOGLE_DOC_MIME: ".md",
    GOOGLE_SHEETS_MIME: ".xlsx",
    _GOOGLE_SLIDES_MIME: ".pptx",
    _DOCX_MIME: ".docx",
    _PPTX_MIME: ".pptx",
    XLSX_MIME: ".xlsx",
    "application/pdf": ".pdf",
}
_READABLE_SUFFIXES: Final = (".md", ".rst", ".txt", ".docx", ".pptx", ".pdf", ".xlsx")
_FOLDER_RE = re.compile(
    r"^(?:https?://drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|open\?id=))?"
    r"(?P<id>[A-Za-z0-9_-]{10,})(?:[/?#&].*)?$"
)


def parse_drive_folder(value: str) -> str | None:
    """Return the folder id from a Drive folder address or a bare id, else ``None``."""
    match = _FOLDER_RE.match(value.strip())
    return match.group("id") if match else None


def top_items(files: list[DriveFile]) -> list[tuple[str, DriveFile]]:
    """Return what an admin can pick, each with the name of the shared folder it is in.

    That is everything directly inside the shared folders, and files that are shared
    on their own.  Deeper folders are left out: they come with the folder above them.
    """
    by_id = {file.id: file for file in files}
    items = []
    for file in files:
        parent = by_id.get(file.parent_id or "")
        if parent is None:
            if file.mime_type != GOOGLE_FOLDER_MIME:
                items.append(("", file))
        elif parent.parent_id not in by_id:
            items.append((parent.name, file))
    return items


def is_readable(file: DriveFile) -> bool:
    """Return True for the file types that the sync can read."""
    return file.mime_type in _SUFFIXES or file.name.lower().endswith(_READABLE_SUFFIXES)


class GDriveContentProvider:
    """Read-only ``ContentProvider`` for one Drive folder, or for one file."""

    # In a repository a .txt is mostly a log or a list of packages; in Drive it is a document.
    extra_include: Final = ("**/*.txt",)

    def __init__(
        self, client: GoogleDriveClient, folder_id: str | None = None, *, file_id: str | None = None
    ) -> None:
        """Read *folder_id* or *file_id* through *client*; the file list is loaded once."""
        if (folder_id is None) == (file_id is None):
            raise ValueError("Give either folder_id or file_id")
        self._client = client
        self._folder_id = folder_id
        self._file_id = file_id
        self._files: dict[str, DriveFile] | None = None
        self._skipped: dict[str, str] = {}

    def _list(self) -> list[tuple[str, DriveFile]]:
        """Return every file with the names of the folders above it, such as ``"A/B/"``."""
        if self._file_id is not None:
            return [("", self._client.get_file(self._file_id))]
        found: list[tuple[str, DriveFile]] = []
        folders = [("", self._folder_id or "")]
        seen = {self._folder_id}
        while folders:
            above, folder_id = folders.pop()
            for file in self._client.list_folder(folder_id):
                if file.mime_type != GOOGLE_FOLDER_MIME:
                    found.append((above, file))
                elif file.id not in seen:
                    seen.add(file.id)
                    folders.append((f"{above}{file.name.replace('/', '-')}/", file.id))
        return found

    def _load(self) -> dict[str, DriveFile]:
        if self._files is None:
            files: dict[str, DriveFile] = {}
            # Sorted by id, so two files with one name keep their paths.
            for above, file in sorted(self._list(), key=lambda item: item[1].id):
                path = f"{above}{file.name}"
                suffix = _SUFFIXES.get(file.mime_type, "")
                if not path.lower().endswith(suffix):
                    path += suffix
                # The size of a Google file includes its pictures, which are not exported.
                size = 0 if file.mime_type in _EXPORTS else file.size or 0
                if reason := skip_reason(path, size):
                    self._skipped[path] = reason
                    continue
                if is_too_large(path, size):
                    self._skipped[path] = "too large"
                    continue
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

    def file_version(self, path: str) -> str | None:
        """Return the hash Drive keeps for *path*, or the time of its last edit.

        Google Docs, Sheets and Slides have no hash.
        """
        file = self._load().get(path)
        if file is None:
            return None
        if file.md5_checksum:
            return file.md5_checksum
        return f"{file.id}@{file.modified_time}" if file.modified_time else None

    def skipped_files(self) -> dict[str, str]:
        """Return the documents that cannot be read: ``{path: reason}``."""
        self._load()
        return dict(self._skipped)

    def web_url(self, path: str) -> str | None:
        """Return the address that opens *path* in Google Drive."""
        file = self._load().get(path)
        if file is None:
            return None
        if file.mime_type in _EXPORTS:
            kind = _EXPORTS[file.mime_type][1]
            return f"https://docs.google.com/{kind}/d/{file.id}/edit"
        return f"https://drive.google.com/file/d/{file.id}/view"

    def read_file(self, path: str) -> str | None:
        """Return the text of *path*, or ``None`` if there is no such file or no text in it."""
        file = self._load().get(path)
        if file is None:
            return None
        if file.mime_type in _EXPORTS:
            try:
                data = self._client.export(file, _EXPORTS[file.mime_type][0])
            except IntegrationError as exc:
                if "too large to be exported" not in str(exc):
                    raise
                return None
        else:
            data = self._client.download(file)
        return to_markdown(path, data)
