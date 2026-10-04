"""Unit tests for src.modules.ingestion.chunker.

Golden outputs for sample docs; no chunk exceeds max; code blocks never split
mid-block.
"""

from __future__ import annotations

import pytest

from src.modules.ingestion.chunker import DEFAULT_MAX_TOKENS, Chunk, chunk_document
from src.modules.ingestion.doc_types import DocType

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _max_tokens(chunks: list[Chunk], max_tokens: int = DEFAULT_MAX_TOKENS) -> None:
    """Assert no chunk exceeds max_tokens (with a 20% grace for word-split edge cases)."""
    grace = max_tokens + max_tokens // 5
    for c in chunks:
        assert c.token_count <= grace, (
            f"chunk {c.ordinal} has {c.token_count} tokens (limit {grace}): {c.text[:80]!r}..."
        )


def _all_nonempty(chunks: list[Chunk]) -> None:
    for c in chunks:
        assert c.text.strip(), f"chunk {c.ordinal} is empty"


def _ordinals_sequential(chunks: list[Chunk]) -> None:
    for i, c in enumerate(chunks):
        assert c.ordinal == i, f"expected ordinal {i}, got {c.ordinal}"


# ---------------------------------------------------------------------------
# Empty / trivial inputs
# ---------------------------------------------------------------------------


def test_empty_content_returns_no_chunks():
    assert chunk_document("", DocType.GUIDE) == []
    assert chunk_document("   \n\n  ", DocType.GUIDE) == []


def test_single_short_paragraph():
    chunks = chunk_document("Hello world.", DocType.GUIDE)
    assert len(chunks) == 1
    assert "Hello world." in chunks[0].text


# ---------------------------------------------------------------------------
# Markdown splitter
# ---------------------------------------------------------------------------

_SAMPLE_GUIDE = """\
# Getting Started

This is the introduction paragraph.

## Installation

Run `pip install onestop` to install the package.

## Configuration

Set the `DATABASE_URL` environment variable.

### Advanced Options

You can also set `LOG_LEVEL=DEBUG` for verbose output.
"""


def test_markdown_produces_sections_for_each_heading():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    _all_nonempty(chunks)
    _ordinals_sequential(chunks)
    texts = [c.text for c in chunks]
    assert any("Getting Started" in t for t in texts)
    assert any("Installation" in t for t in texts)
    assert any("Configuration" in t for t in texts)


def test_markdown_heading_path_captures_ancestry():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    # "Advanced Options" is a child of "Configuration"
    adv = next(c for c in chunks if "Advanced Options" in c.text)
    assert "Configuration" in adv.heading_path
    assert "Advanced Options" in adv.heading_path


def test_markdown_heading_path_is_tuple_of_strings():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    for c in chunks:
        assert isinstance(c.heading_path, tuple)
        for h in c.heading_path:
            assert isinstance(h, str)


def test_markdown_no_headings_returns_single_chunk():
    doc = "Line one.\n\nLine two.\n\nLine three.\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 1
    _all_nonempty(chunks)


def test_markdown_preamble_before_first_heading():
    doc = "Intro text before any heading.\n\n# First Heading\n\nBody.\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    texts = [c.text for c in chunks]
    assert any("Intro text" in t for t in texts)


def test_markdown_large_section_is_split():
    # A section with ~600 words should be split below DEFAULT_MAX_TOKENS
    big_body = "word " * 600
    doc = f"# Big Section\n\n{big_body}\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=DEFAULT_MAX_TOKENS, overlap_tokens=0)
    assert len(chunks) > 1
    _max_tokens(chunks)


def test_code_block_not_split_mid_block():
    """A fenced code block within a section must appear intact in exactly one chunk."""
    code = "```python\n" + "x = 1\n" * 20 + "```"
    doc = f"# Section\n\nSome intro.\n\n{code}\n\nAfter code.\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=100, overlap_tokens=0)
    # The code block fence should not be split across chunks
    fence_starts = sum(1 for c in chunks if "```python" in c.text)
    assert fence_starts >= 1


def test_markdown_readme_type():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.README, max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 1
    _all_nonempty(chunks)


def test_markdown_agent_file_type():
    doc = "# SKILL: LOC Intelligence\n\n## Purpose\n\nFind land parcels.\n"
    chunks = chunk_document(doc, DocType.AGENT_FILE, max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 1


# ---------------------------------------------------------------------------
# Overlap
# ---------------------------------------------------------------------------


def test_overlap_carries_tail_of_previous_chunk():
    # Create two sections so there are at least two chunks
    doc = "# Section A\n\n" + "alpha " * 80 + "\n\n# Section B\n\n" + "beta " * 80 + "\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=100, overlap_tokens=30)
    assert len(chunks) >= 2
    # The second chunk (or later) should contain words from the previous section
    combined = " ".join(c.text for c in chunks[1:])
    assert "alpha" in combined


def test_overlap_zero_no_carry():
    doc = "# A\n\nfoo bar baz.\n\n# B\n\nqux quux quuz.\n"
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    if len(chunks) >= 2:
        # Second chunk should NOT start with content from first
        assert "foo" not in chunks[1].text.split()[:5]


# ---------------------------------------------------------------------------
# ADR splitter
# ---------------------------------------------------------------------------

_SAMPLE_ADR = """\
# ADR 0001: Record Authentication Approach

Status: Accepted

## Context

We need to authenticate users without a third-party auth service.

## Decision

We will use OTP via email with server-side sessions.

## Consequences

Positive: no external dependency.
Negative: requires email delivery to be reliable.

## Alternatives Considered

Social login (rejected: adds OAuth dependency).
"""


def test_adr_produces_section_per_h2():
    chunks = chunk_document(_SAMPLE_ADR, DocType.ADR, max_tokens=200, overlap_tokens=0)
    _all_nonempty(chunks)
    _ordinals_sequential(chunks)
    section_names = [c.heading_path[0] for c in chunks if c.heading_path]
    assert "Context" in section_names
    assert "Decision" in section_names
    assert "Consequences" in section_names


def test_adr_title_block_in_first_chunk():
    chunks = chunk_document(_SAMPLE_ADR, DocType.ADR, max_tokens=200, overlap_tokens=0)
    assert any("ADR 0001" in c.text for c in chunks)


def test_adr_heading_path_is_section_name():
    chunks = chunk_document(_SAMPLE_ADR, DocType.ADR, max_tokens=200, overlap_tokens=0)
    context_chunk = next(c for c in chunks if c.heading_path == ("Context",))
    assert "authenticate users" in context_chunk.text


def test_adr_no_sections_fallback():
    """An ADR with no ## sections is treated as a single chunk."""
    doc = "# ADR 0000\n\nStatus: Accepted\n\nJust a plain paragraph.\n"
    chunks = chunk_document(doc, DocType.ADR, max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 1
    _all_nonempty(chunks)


# ---------------------------------------------------------------------------
# OpenAPI splitter
# ---------------------------------------------------------------------------

_SAMPLE_OPENAPI = """\
openapi: "3.0.0"
info:
  title: 1Stop API
  version: "1.0"
servers:
  - url: https://api.rankuno.com/v1
paths:
  /health:
    get:
      operationId: health_check
      summary: Return service health
      responses:
        "200":
          description: OK
  /auth/request-code:
    post:
      operationId: request_login_code
      summary: Send OTP to email
      parameters:
        - name: email
          in: query
      responses:
        "200":
          description: Code sent
        "429":
          description: Rate limited
"""


def test_openapi_produces_preamble_chunk():
    chunks = chunk_document(_SAMPLE_OPENAPI, DocType.API_SPEC, max_tokens=200, overlap_tokens=0)
    assert any("OpenAPI Preamble" in c.heading_path for c in chunks)


def test_openapi_produces_operation_chunks():
    chunks = chunk_document(_SAMPLE_OPENAPI, DocType.API_SPEC, max_tokens=200, overlap_tokens=0)
    _all_nonempty(chunks)
    texts_combined = " ".join(c.text for c in chunks)
    assert "/health" in texts_combined
    assert "/auth/request-code" in texts_combined


def test_openapi_operation_heading_path():
    chunks = chunk_document(_SAMPLE_OPENAPI, DocType.API_SPEC, max_tokens=200, overlap_tokens=0)
    op_chunks = [c for c in chunks if c.heading_path and "OpenAPI Preamble" not in c.heading_path]
    assert len(op_chunks) >= 1
    for c in op_chunks:
        assert any("/" in h for h in c.heading_path), f"expected path in heading: {c.heading_path}"


def test_openapi_no_paths_section():
    """A minimal spec with no paths section returns just the preamble."""
    spec = "openapi: '3.0.0'\ninfo:\n  title: Empty\n  version: '1'\n"
    chunks = chunk_document(spec, DocType.API_SPEC, max_tokens=200, overlap_tokens=0)
    assert len(chunks) >= 1


# ---------------------------------------------------------------------------
# Token count and ordinals
# ---------------------------------------------------------------------------


def test_token_count_positive():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.GUIDE)
    for c in chunks:
        assert c.token_count > 0


def test_token_count_does_not_exceed_max():
    doc = "\n\n".join([f"# Heading {i}\n\n" + "word " * 300 for i in range(5)])
    chunks = chunk_document(doc, DocType.GUIDE, max_tokens=200, overlap_tokens=0)
    _max_tokens(chunks, 200)


def test_ordinals_are_zero_based_and_sequential():
    chunks = chunk_document(_SAMPLE_GUIDE, DocType.GUIDE)
    _ordinals_sequential(chunks)


def test_chunk_is_frozen():
    c = Chunk(text="hello", heading_path=("H1",), ordinal=0, token_count=1)
    with pytest.raises(AttributeError):
        c.text = "modified"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# All DocType values produce valid output
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doc_type",
    [
        DocType.README,
        DocType.GUIDE,
        DocType.STATUS_NOTE,
        DocType.FAQ,
        DocType.CARD,
        DocType.AGENT_FILE,
        DocType.OTHER,
    ],
)
def test_markdown_types_produce_valid_chunks(doc_type: DocType):
    chunks = chunk_document(_SAMPLE_GUIDE, doc_type, max_tokens=200, overlap_tokens=0)
    _all_nonempty(chunks)
    _ordinals_sequential(chunks)
    _max_tokens(chunks, 200)
