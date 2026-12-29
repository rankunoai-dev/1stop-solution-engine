"""Convert a document file to Markdown.

Every source (GitHub, Google Drive) hands over raw bytes and gets text back, so
the secret scan, the chunker and the search treat all file types the same way.
"""

from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable, Iterable, Iterator
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Any, Final

__all__ = ["OFFICE_SUFFIXES", "is_too_large", "skip_reason", "to_markdown"]

_logger = logging.getLogger(__name__)

OFFICE_SUFFIXES: Final = frozenset({".docx", ".pptx", ".pdf", ".xlsx"})
_OLD_SUFFIXES: Final = frozenset({".doc", ".ppt", ".xls"})

_MAX_TEXT_BYTES: Final = 1_048_576  # 1 MiB
_MAX_OFFICE_BYTES: Final = 15_728_640  # 15 MiB: mostly pictures, which are dropped
# A small office file can unpack to gigabytes; no real document comes close to this.
_MAX_UNPACKED_BYTES: Final = 209_715_200  # 200 MiB
_MAX_ROWS_PER_SHEET: Final = 5_000


def _suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


def is_too_large(path: str, size: int) -> bool:
    """Return True if a file of *size* bytes is over the limit for its type."""
    return size > (_MAX_OFFICE_BYTES if _suffix(path) in OFFICE_SUFFIXES else _MAX_TEXT_BYTES)


def skip_reason(path: str, size: int) -> str | None:
    """Say why a document cannot be read, or ``None`` if it can (or is no document)."""
    suffix = _suffix(path)
    if suffix in _OLD_SUFFIXES:
        return f"old format, save it as {suffix}x"
    if suffix in OFFICE_SUFFIXES | {".md", ".rst", ".txt"} and is_too_large(path, size):
        return "too large"
    return None


def to_markdown(path: str, data: bytes) -> str | None:
    """Return the text of *data*, or ``None`` if there is no readable text in it.

    A damaged or protected file also gives ``None``: one bad file must not stop
    the sync of all the others.
    """
    suffix = _suffix(path)
    reader = _READERS.get(suffix)
    if reader is None:
        return _decode(data)
    try:
        if suffix != ".pdf":
            _check_unpacked_size(data)
        text = reader(data)
    except Exception as exc:
        # The libraries raise many different errors for files they cannot parse.
        _logger.warning("could not read %s: %s", path, type(exc).__name__)
        return None
    # Postgres accepts neither NUL characters nor half surrogate pairs.
    text = text.replace("\0", "").encode("utf-8", "replace").decode("utf-8").strip()
    return text or None


def _decode(data: bytes) -> str | None:
    """Decode a text file; ``None`` if it is not text."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif b"\0" in data:
        return None
    else:
        encoding = "utf-8-sig"
    try:
        return data.decode(encoding).replace("\0", "")
    except UnicodeDecodeError:
        return None


def _check_unpacked_size(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > _MAX_UNPACKED_BYTES:
            raise ValueError("unpacked size is over the limit")


def _table(rows: Iterable[Iterable[str]]) -> str:
    """Return *rows* as a Markdown table; the first row is the header."""
    lines = [
        "| " + " | ".join(" ".join(c.split()).replace("|", "\\|") for c in row) + " |"
        for row in rows
    ]
    if len(lines) > 1:
        lines.insert(1, "|" + " --- |" * (lines[0].count(" | ") + 1))
    return "\n".join(lines)


def _read_docx(data: bytes) -> str:
    import docx  # noqa: PLC0415
    from docx.table import Table  # noqa: PLC0415

    blocks: list[str] = []
    for item in docx.Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            blocks.append(_table([cell.text for cell in row.cells] for row in item.rows))
            continue
        text = item.text.strip()
        if not text:
            continue
        style = (item.style.name if item.style is not None else None) or ""
        if style == "Title":
            text = f"# {text}"
        elif style.startswith("Heading ") and style[8:].isdigit():
            text = f"{'#' * min(int(style[8:]), 6)} {text}"
        elif style.startswith("List"):
            text = f"- {text}"
        blocks.append(text)
    return "\n\n".join(blocks)


def _shape_texts(shapes: Any, title_id: int | None) -> Iterator[str]:
    """Yield the text of *shapes*, also inside groups, without the slide title."""
    for shape in shapes:
        if hasattr(shape, "shapes"):
            yield from _shape_texts(shape.shapes, title_id)
        elif getattr(shape, "has_table", False):
            yield _table([cell.text for cell in row.cells] for row in shape.table.rows)
        elif shape.has_text_frame and shape.shape_id != title_id:
            yield "\n".join(p.text for p in shape.text_frame.paragraphs if p.text.strip())


def _read_pptx(data: bytes) -> str:
    import pptx  # noqa: PLC0415

    blocks: list[str] = []
    for number, slide in enumerate(pptx.Presentation(io.BytesIO(data)).slides, start=1):
        title = slide.shapes.title
        name = " ".join(title.text_frame.text.split()) if title is not None else ""
        texts = list(_shape_texts(slide.shapes, title.shape_id if title is not None else None))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            texts.append(f"Notes: {notes}" if notes else "")
        texts = [text for text in texts if text.strip()]
        if name or texts:
            blocks.append(f"## Slide {number}: {name}" if name else f"## Slide {number}")
            blocks += texts
    return "\n\n".join(blocks)


def _read_pdf(data: bytes) -> str:
    import pypdf  # noqa: PLC0415

    blocks: list[str] = []
    for number, page in enumerate(pypdf.PdfReader(io.BytesIO(data)).pages, start=1):
        text = page.extract_text().strip()
        if text:
            blocks.append(f"## Page {number}\n\n{text}")
    return "\n\n".join(blocks)


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())


def _read_xlsx(data: bytes) -> str:
    """Write every row as ``Column: value; …``, so a row is clear without its header."""
    import openpyxl  # noqa: PLC0415

    # data_only gives the results of formulas instead of the formulas.
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    blocks: list[str] = []
    for sheet in book.worksheets:
        if sheet.sheet_state != "visible":
            continue
        header: list[str] | None = None
        rows: list[str] = []
        for values in sheet.iter_rows(values_only=True):
            cells = [_cell(value) for value in values]
            filled = [i for i, cell in enumerate(cells) if cell]
            if not filled:
                continue
            if header is None:
                if len(filled) == 1:  # a title above the table
                    rows.append(cells[filled[0]])
                else:
                    header = cells
                continue
            if len(rows) >= _MAX_ROWS_PER_SHEET:
                rows.append(f"Only the first {_MAX_ROWS_PER_SHEET} rows were read.")
                break
            rows.append(
                "; ".join(
                    f"{header[i]}: {cells[i]}" if i < len(header) and header[i] else cells[i]
                    for i in filled
                )
            )
        if header is not None and not rows:
            rows = ["; ".join(cell for cell in header if cell)]
        if rows:
            blocks += [f"## Sheet: {sheet.title}", *rows]
    return "\n\n".join(blocks)


_READERS: Final[dict[str, Callable[[bytes], str]]] = {
    ".docx": _read_docx,
    ".pptx": _read_pptx,
    ".pdf": _read_pdf,
    ".xlsx": _read_xlsx,
}
