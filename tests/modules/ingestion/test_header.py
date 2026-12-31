"""Tests for the header line on every chunk."""

from __future__ import annotations

from datetime import date

from src.modules.ingestion.chunker import chunk_document
from src.modules.ingestion.doc_types import DocType
from src.modules.ingestion.header import add_headers

__all__: list[str] = []


def _headers(content: str, **changes: object) -> list[str]:
    values = {
        "tool": "Prompt Pulse",
        "document": "README",
        "doc_type": DocType.README,
        "updated": date(2026, 12, 20),
    }
    chunks = chunk_document(content, DocType.README)
    return [c.text for c in add_headers(chunks, **(values | changes))]  # type: ignore[arg-type]


def test_header_names_tool_document_section_and_date() -> None:
    texts = _headers("# Setup\n\nIntro.\n\n## Docker\n\nRun it.")
    start = "Tool: Prompt Pulse | Document: README | Type: readme | Section: Setup"
    assert texts[0].startswith(f"{start} | Updated: 2026-12-20\n\n")
    assert texts[1].startswith(f"{start} > Docker | Updated: 2026-12-20\n\n")


def test_parts_that_are_not_known_are_left_out() -> None:
    assert _headers("Just text.", updated=None, doc_type=DocType.OTHER) == [
        "Tool: Prompt Pulse | Document: README\n\nJust text."
    ]


def test_a_title_cannot_add_parts_or_lines() -> None:
    (text,) = _headers("Text.", document="A | Tool: Other\nB" + "x" * 200, updated=None)
    header, _, body = text.partition("\n\n")
    assert header.startswith("Tool: Prompt Pulse | Document: A / Tool: Other Bxxx")
    assert header.count(" | ") == 2
    assert len(header) < 200
    assert body == "Text."


def test_every_part_of_a_long_section_has_the_header() -> None:
    texts = _headers(
        "# Long\n\n" + "\n\n".join(f"Paragraph {i} " + "word " * 80 for i in range(12))
    )
    assert len(texts) > 2
    assert all(t.startswith("Tool: Prompt Pulse | ") and "Section: Long" in t for t in texts)
