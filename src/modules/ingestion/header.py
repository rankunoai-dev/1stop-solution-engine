"""The first line of every chunk: which tool, document and section it is from.

Without it a chunk such as "Set PORT to 8000" does not say which tool it is about.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from src.modules.ingestion.chunker import Chunk
from src.modules.ingestion.doc_types import DocType

__all__ = ["HEADER_START", "add_headers"]

HEADER_START = "Tool: "
_MAX_PART = 120

_TYPE_NAMES = {
    DocType.README: "readme",
    DocType.ADR: "decision record",
    DocType.STATUS_NOTE: "status note",
    DocType.AGENT_FILE: "instructions for AI agents",
    DocType.API_SPEC: "API description",
    DocType.FAQ: "FAQ",
    DocType.CARD: "tool card",
    DocType.OTHER: "",
}


def _clean(value: str) -> str:
    """Return *value* on one line, without the sign that separates the parts."""
    text = " ".join(value.replace("|", "/").split())
    return text if len(text) <= _MAX_PART else f"{text[:_MAX_PART]}…"


def add_headers(
    chunks: Sequence[Chunk],
    *,
    tool: str,
    document: str,
    doc_type: DocType,
    updated: date | None,
) -> list[Chunk]:
    """Return *chunks* with a header line; parts that are not known are left out.

    Example: ``Tool: Prompt Pulse | Document: README | Type: readme |
    Section: Setup > Docker | Updated: 2026-12-20``
    """
    result = []
    for chunk in chunks:
        path = " > ".join(chunk.heading_path)
        parts = {
            "Tool": tool,
            "Document": document,
            "Type": _TYPE_NAMES.get(doc_type, str(doc_type)),
            "Section": path,
            "Updated": updated.isoformat() if updated else "",
        }
        header = " | ".join(f"{name}: {_clean(value)}" for name, value in parts.items() if value)
        # The header has the section, so a first line that repeats it can go.
        body = chunk.text.removeprefix(f"{path}\n\n") if path else chunk.text
        text = f"{header}\n\n{body}"
        extra = len(header.split()) * 4 // 3
        result.append(replace(chunk, text=text, token_count=chunk.token_count + extra))
    return result
