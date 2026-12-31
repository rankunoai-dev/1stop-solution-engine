"""Tests for src.integrations.documents.convert."""

from __future__ import annotations

import io
import zipfile
from datetime import datetime

import docx
import openpyxl
import pptx
import pytest
from pptx.util import Inches

from src.integrations.documents import convert
from src.integrations.documents.convert import is_too_large, skip_reason, to_markdown


def _bytes(document: object) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)  # type: ignore[attr-defined]
    return buffer.getvalue()


def _pdf(text: str) -> bytes:
    """Build a one-page PDF by hand; *text* may be empty, like a scan."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start


def test_word_keeps_headings_lists_and_tables_in_order() -> None:
    document = docx.Document()
    document.add_heading("Guide", 0)
    document.add_heading("Setup", 1)
    document.add_paragraph("Install it.")
    document.add_paragraph("First step", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip(table._cells, ["Name", "Use", "A|B", "Reports"], strict=True):
        cell.text = text
    document.add_heading("Usage", 2)

    assert to_markdown("Guide.DOCX", _bytes(document)) == (
        "# Guide\n\n# Setup\n\nInstall it.\n\n- First step\n\n"
        "| Name | Use |\n| --- | --- |\n| A\\|B | Reports |\n\n## Usage"
    )


def test_powerpoint_has_one_section_per_slide() -> None:
    deck = pptx.Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Plan"
    slide.placeholders[1].text = "Ship it"
    slide.notes_slide.notes_text_frame.text = "Say hello"
    empty = deck.slides.add_slide(deck.slide_layouts[6])
    box = empty.shapes.add_textbox(Inches(1), Inches(1), Inches(1), Inches(1))
    box.text_frame.text = "No title here"

    assert to_markdown("deck.pptx", _bytes(deck)) == (
        "## Slide 1: Plan\n\nShip it\n\nNotes: Say hello\n\n## Slide 2\n\nNo title here"
    )


def test_excel_rows_name_their_columns() -> None:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Tools"
    for row in (["Tool list"], [], ["Name", "Since", "Users"], ["Rank", datetime(2026, 1, 2), 3.0]):
        sheet.append(row)
    book.create_sheet("Secret").sheet_state = "hidden"
    book["Secret"].append(["a", "b"])

    text = to_markdown("tools.xlsx", _bytes(book))
    assert text == "## Sheet: Tools\n\nTool list\n\nName: Rank; Since: 2026-01-02; Users: 3"


def test_pdf_text_is_read_by_page() -> None:
    assert to_markdown("a.pdf", _pdf("Hello world")) == "## Page 1\n\nHello world"


def test_scanned_pdf_has_no_text() -> None:
    assert to_markdown("scan.pdf", _pdf("")) is None


@pytest.mark.parametrize("name", ["a.docx", "a.pptx", "a.xlsx", "a.pdf"])
def test_damaged_file_gives_none(name: str) -> None:
    assert to_markdown(name, b"not a real file") is None


def test_file_that_unpacks_to_too_much_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(convert, "_MAX_UNPACKED_BYTES", 10)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "x" * 11)
    assert to_markdown("bomb.docx", buffer.getvalue()) is None


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ("\ufeffhällo".encode(), "hällo"),
        ("hällo".encode("utf-16"), "hällo"),
        (b"\x89PNG\x00", None),
        (b"\xff\xfb\x90", None),
    ],
)
def test_text_files(data: bytes, expected: str | None) -> None:
    assert to_markdown("notes.txt", data) == expected


def test_limits_depend_on_the_type() -> None:
    assert is_too_large("a.md", 2_000_000)
    assert not is_too_large("a.docx", 2_000_000)
    assert skip_reason("a.pdf", 30_000_000) == "too large"
    assert skip_reason("a.doc", 1) == "old format, save it as .docx"
    assert skip_reason("photo.png", 30_000_000) is None
