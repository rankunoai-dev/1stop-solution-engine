"""Tests for src.integrations.gdrive.folder (R1.4)."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
import respx

from src.core.errors import IntegrationError
from src.integrations.gdrive.client import DriveFile, GoogleDriveClient
from src.integrations.gdrive.folder import (
    GDriveContentProvider,
    parse_drive_folder,
    top_items,
)
from tests.integrations.gdrive.test_gdrive_client import _make_sa_b64

_FILES = "https://www.googleapis.com/drive/v3/files"
_DOC = "application/vnd.google-apps.document"
_FOLDER_ID = "folder-12345"


def _item(file_id: str, name: str, mime: str = "text/markdown", **extra: str) -> dict[str, str]:
    return {"id": file_id, "name": name, "mimeType": mime, "modifiedTime": "t1", **extra}


@pytest.fixture
def drive() -> Iterator[GoogleDriveClient]:
    with respx.mock:
        respx.post("https://oauth2.googleapis.com/token").respond(json={"access_token": "t"})
        with GoogleDriveClient(_make_sa_b64()) as client:
            yield client


def _provider(drive: GoogleDriveClient, *items: dict[str, str]) -> GDriveContentProvider:
    respx.get(_FILES).respond(json={"files": list(items)})
    return GDriveContentProvider(drive, _FOLDER_ID)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://drive.google.com/drive/folders/1AbC_def-456?usp=sharing", "1AbC_def-456"),
        ("https://drive.google.com/drive/u/0/folders/1AbC_def-456", "1AbC_def-456"),
        (" 1AbC_def-456 ", "1AbC_def-456"),
        ("https://example.com/drive/folders/1AbC_def-456", None),
        ("short", None),
    ],
)
def test_parse_drive_folder(value: str, expected: str | None) -> None:
    assert parse_drive_folder(value) == expected


def test_reads_docs_as_markdown_and_files_as_they_are(drive: GoogleDriveClient) -> None:
    provider = _provider(
        drive,
        _item("d1", "Guide", _DOC, size="9999999"),
        _item("f1", "README.md", size="20"),
        _item("f2", "big.md", size="2000000"),
    )
    export = respx.get(f"{_FILES}/d1/export").respond(text="# Guide")
    respx.get(f"{_FILES}/f1").respond(text="# Read me")

    assert provider.list_paths() == ["Guide.md", "README.md"]
    assert provider.read_file("Guide.md") == "# Guide"
    assert export.calls.last.request.url.params["mimeType"] == "text/markdown"
    assert provider.read_file("README.md") == "# Read me"
    assert provider.read_file("1stop.yaml") is None


def test_files_with_one_name_are_all_kept(drive: GoogleDriveClient) -> None:
    provider = _provider(drive, _item("b", "Guide", _DOC), _item("a", "Guide.md"))
    assert provider.list_paths() == ["Guide (b).md", "Guide.md"]


def test_revision_changes_with_edit_and_rename(drive: GoogleDriveClient) -> None:
    first = _provider(drive, _item("a", "A.md")).current_revision()
    assert _provider(drive, _item("a", "A.md")).current_revision() == first
    assert _provider(drive, _item("a", "B.md")).current_revision() != first
    edited = _item("a", "A.md") | {"modifiedTime": "t2"}
    assert _provider(drive, edited).current_revision() != first


def test_all_pages_are_read(drive: GoogleDriveClient) -> None:
    route = respx.get(_FILES)
    route.side_effect = [
        httpx.Response(200, json={"files": [_item("a", "A.md")], "nextPageToken": "p2"}),
        httpx.Response(200, json={"files": [_item("b", "B.md")]}),
    ]
    assert GDriveContentProvider(drive, _FOLDER_ID).list_paths() == ["A.md", "B.md"]
    assert route.calls.last.request.url.params["pageToken"] == "p2"


def test_folder_that_is_not_shared_is_an_error(drive: GoogleDriveClient) -> None:
    provider = _provider(drive)
    respx.get(f"{_FILES}/{_FOLDER_ID}").respond(404)
    with pytest.raises(IntegrationError, match="not shared"):
        provider.list_paths()


def test_empty_shared_folder_has_no_files(drive: GoogleDriveClient) -> None:
    provider = _provider(drive)
    respx.get(f"{_FILES}/{_FOLDER_ID}").respond(json={"id": _FOLDER_ID})
    assert provider.list_paths() == []


def test_web_url_opens_docs_and_files(drive: GoogleDriveClient) -> None:
    provider = _provider(drive, _item("d1", "Guide", _DOC), _item("f1", "README.md"))
    assert provider.web_url("Guide.md") == "https://docs.google.com/document/d/d1/edit"
    assert provider.web_url("README.md") == "https://drive.google.com/file/d/f1/view"
    assert provider.web_url("missing.md") is None


_SHEET = "application/vnd.google-apps.spreadsheet"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def test_office_and_google_files_get_their_ending(drive: GoogleDriveClient) -> None:
    provider = _provider(
        drive,
        _item("s1", "Plan", _SHEET),
        _item("w1", "Report", _DOCX, size="9000000"),
        _item("w2", "Old.doc", "application/msword", size="5"),
    )
    assert provider.list_paths() == ["Plan.xlsx", "Report.docx"]
    assert provider.web_url("Plan.xlsx") == "https://docs.google.com/spreadsheets/d/s1/edit"
    assert provider.skipped_files() == {"Old.doc": "old format, save it as .docx"}


def test_version_is_the_hash_or_the_last_edit(drive: GoogleDriveClient) -> None:
    provider = _provider(drive, _item("d1", "Guide", _DOC), _item("f1", "A.md", md5Checksum="m1"))
    assert provider.file_version("A.md") == "m1"
    assert provider.file_version("Guide.md") == "d1@t1"
    assert provider.file_version("gone.md") is None


def test_google_file_too_large_to_export_does_not_stop_the_sync(drive: GoogleDriveClient) -> None:
    provider = _provider(drive, _item("s1", "Plan", _SHEET))
    respx.get(f"{_FILES}/s1/export").respond(
        403, json={"error": {"message": "This file is too large to be exported."}}
    )
    assert provider.read_file("Plan.xlsx") is None


def test_one_file_can_be_the_source(drive: GoogleDriveClient) -> None:
    respx.get(f"{_FILES}/f1").respond(json=_item("f1", "Notes.txt", "text/plain"))
    provider = GDriveContentProvider(drive, file_id="f1")
    assert provider.list_paths() == ["Notes.txt"]
    with pytest.raises(ValueError, match="either"):
        GDriveContentProvider(drive)


def test_folders_inside_the_folder_are_read_too(drive: GoogleDriveClient) -> None:
    folder = "application/vnd.google-apps.folder"
    inside = {
        _FOLDER_ID: [_item("a", "Guide.md"), _item("s1", "tool/1", folder)],
        "s1": [_item("b", "Guide.md"), _item("s2", "more", folder)],
        # A folder can be reached twice; it is read once.
        "s2": [_item("c", "Notes", _DOC), _item("s1", "tool/1", folder)],
    }

    def answer(request: httpx.Request) -> httpx.Response:
        folder_id = request.url.params["q"].split("'")[1]
        return httpx.Response(200, json={"files": inside[folder_id]})

    route = respx.get(_FILES).mock(side_effect=answer)
    provider = GDriveContentProvider(drive, _FOLDER_ID)
    assert provider.list_paths() == ["Guide.md", "tool-1/Guide.md", "tool-1/more/Notes.md"]
    assert provider.web_url("tool-1/Guide.md") == "https://drive.google.com/file/d/b/view"
    assert route.call_count == 3


def test_picker_offers_direct_children_of_shared_folders_only() -> None:
    """Root "Docs" is shared; "Sub" is inside it and "Deep" is inside "Sub".

    The picker offers "Sub" (a direct child) but not "Deep" or the files under it.
    """
    folder = "application/vnd.google-apps.folder"
    files = [
        DriveFile(id="root", name="Docs", mime_type=folder, parents=["hidden"]),
        DriveFile(id="sub", name="Sub", mime_type=folder, parents=["root"]),
        DriveFile(id="deep", name="Deep", mime_type=folder, parents=["sub"]),
        DriveFile(id="a", name="a.md", mime_type="text/markdown", parents=["root"]),
        DriveFile(id="b", name="b.md", mime_type="text/markdown", parents=["sub"]),
        DriveFile(id="c", name="c.md", mime_type="text/markdown", parents=["deep"]),
    ]
    assert [(folder_name, f.id) for folder_name, f in top_items(files)] == [
        ("Docs", "sub"),
        ("Docs", "a"),
    ]
