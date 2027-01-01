"""Chunker: split documents into overlapping text segments for the search index.

Three splitting strategies are supported, selected by ``DocType``:

* **Markdown** (``readme``, ``guide``, ``status_note``, ``faq``, ``card``,
  ``agent_file``, ``other``): split on ATX headings (``#`` … ``######``),
  keeping the heading path as context prefix.  Long sections that still exceed
  ``max_tokens`` are further split on blank lines and then on words.

* **ADR** (``adr``): treat the whole document as one chunk per top-level
  section (``## Context``, ``## Decision``, ``## Consequences``, etc.).
  ADRs are short enough that word splitting is a fallback, not the primary path.

* **OpenAPI** (``api_spec``): one chunk per operation (``operationId`` +
  summary + parameters + response codes) extracted with a lightweight YAML
  scanner.  The spec preamble (``info``, ``servers``, ``components/schemas``)
  becomes a separate introductory chunk.  A JSON spec is turned into YAML first,
  and a file in any other shape is split like Markdown, so it is never left out.

Each returned ``Chunk`` carries:
  * ``text`` — the text content (heading prefix + body)
  * ``heading_path`` — ordered list of headings leading to this chunk
  * ``ordinal`` — 0-based position within the document
  * ``token_count`` — approximate count (``len(text.split()) * 4 // 3``)

Token counting uses the fast word-count heuristic (≈ 1.33 tokens per word).
The embedder (R1.7) will replace this with a real tokenizer when it fits in
the pipeline; the heuristic is accurate enough for the split decisions here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import yaml

from src.modules.ingestion.doc_types import DocType

__all__ = ["Chunk", "chunk_document"]

# ---------------------------------------------------------------------------
# Configuration defaults
# ---------------------------------------------------------------------------

DEFAULT_MAX_TOKENS: int = 400
DEFAULT_OVERLAP_TOKENS: int = 50

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Chunk:
    """A single indexable text segment produced by ``chunk_document``."""

    text: str
    heading_path: tuple[str, ...] = field(default_factory=tuple)
    ordinal: int = 0
    token_count: int = 0


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def chunk_document(
    content: str,
    doc_type: DocType,
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Split *content* into overlapping ``Chunk`` objects.

    Args:
        content: Raw document text.
        doc_type: Determines which splitting strategy is used.
        max_tokens: Soft upper bound on tokens per chunk.  A chunk may exceed
            this by a small margin if no clean split point exists.
        overlap_tokens: Target number of tokens carried from the end of one
            chunk into the start of the next.

    Returns:
        Ordered list of non-empty ``Chunk`` objects with consecutive ordinals
        starting at 0.
    """
    if not content.strip():
        return []

    if doc_type == DocType.API_SPEC:
        raw = _split_openapi(_json_to_yaml(content), max_tokens)
        if not raw:
            raw = _split_markdown(content, max_tokens)
    elif doc_type == DocType.ADR:
        raw = _split_adr(content, max_tokens)
    else:
        raw = _split_markdown(content, max_tokens)

    return _assign_overlap_and_ordinals(raw, overlap_tokens)


# ---------------------------------------------------------------------------
# Strategy: Markdown
# ---------------------------------------------------------------------------

# ATX heading: optional leading whitespace, 1-6 #, space, text
_HEADING_RE: re.Pattern[str] = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)

# Fenced code blocks (``` or ~~~) — must not be split
_FENCE_RE: re.Pattern[str] = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _find_fence_ranges(content: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` char spans for fenced code blocks (``` or ~~~)."""
    ranges: list[tuple[int, int]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_start = 0
    offset = 0

    for line in content.splitlines(keepends=True):
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                fence_start = offset
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and line[m.end() :].strip() == ""
            ):
                ranges.append((fence_start, offset + len(line)))
                in_fence = False
        offset += len(line)

    if in_fence:
        ranges.append((fence_start, len(content)))
    return ranges


def _matches_outside_fences(
    content: str,
    pattern: re.Pattern[str],
) -> list[re.Match[str]]:
    """Return regex matches from *content* that do not fall inside code fences."""
    ranges = _find_fence_ranges(content)
    if not ranges:
        return list(pattern.finditer(content))
    matches: list[re.Match[str]] = []
    for m in pattern.finditer(content):
        pos = m.start()
        if not any(start <= pos < end for start, end in ranges):
            matches.append(m)
    return matches


def _split_markdown(
    content: str,
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """Return ``(text, heading_path)`` pairs for Markdown content.

    Splits on ATX headings (``#`` … ``######``) outside fenced code blocks.
    Each heading introduces a new chunk carrying that heading's full ancestry
    path.  Sections that still exceed ``max_tokens`` are split further on blank
    lines (preserving paragraph and code-block semantics) and, as a last
    resort, on word boundaries.
    """
    # Find all heading positions outside fenced code blocks
    heading_matches = _matches_outside_fences(content, _HEADING_RE)

    if not heading_matches:
        # No headings: treat the whole document as one section
        return _oversized_split(content, (), max_tokens)

    # Build sections: each section is (start, end, level, heading_text)
    sections: list[tuple[int, int, int, str]] = []
    for i, m in enumerate(heading_matches):
        start = m.start()
        end = heading_matches[i + 1].start() if i + 1 < len(heading_matches) else len(content)
        level = len(m.group(1))
        heading_text = m.group(2).strip()
        sections.append((start, end, level, heading_text))

    # Preamble: content before the first heading
    preamble = content[: heading_matches[0].start()].strip()

    result: list[tuple[str, tuple[str, ...]]] = []
    if preamble:
        result.extend(_oversized_split(preamble, (), max_tokens))

    # Maintain a heading stack to build the ancestry path
    stack: list[tuple[int, str]] = []  # (level, text)
    for start, end, level, heading_text in sections:
        # Pop stack entries that are at this level or deeper
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading_text))
        heading_path = tuple(h for _, h in stack)

        body = content[start:end].strip()
        if not body:
            continue

        # Prefix each chunk with its heading path for standalone readability
        prefix = " > ".join(heading_path)
        text = f"{prefix}\n\n{body}" if len(heading_path) > 1 else body

        result.extend(_oversized_split(text, heading_path, max_tokens))

    return result


# ---------------------------------------------------------------------------
# Strategy: ADR
# ---------------------------------------------------------------------------

# Standard ADR section headings (H2 level)
_ADR_SECTION_RE: re.Pattern[str] = re.compile(r"^##\s+(.+)$", re.MULTILINE)


def _split_adr(
    content: str,
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """One chunk per top-level ``##`` section; the H1 title goes in the first chunk."""
    sections = _matches_outside_fences(content, _ADR_SECTION_RE)

    if not sections:
        return _oversized_split(content, (), max_tokens)

    result: list[tuple[str, tuple[str, ...]]] = []

    # Title block: everything before the first ## section
    title_block = content[: sections[0].start()].strip()
    if title_block:
        result.extend(_oversized_split(title_block, (), max_tokens))

    for i, m in enumerate(sections):
        section_end = sections[i + 1].start() if i + 1 < len(sections) else len(content)
        section_text = content[m.start() : section_end].strip()
        heading = m.group(1).strip()
        if section_text:
            result.extend(_oversized_split(section_text, (heading,), max_tokens))

    return result


# ---------------------------------------------------------------------------
# Strategy: OpenAPI
# ---------------------------------------------------------------------------

# Matches an HTTP operation inside a path item: GET/POST/PUT/DELETE/PATCH/…
_HTTP_METHODS: frozenset[str] = frozenset(
    {"get", "post", "put", "delete", "patch", "options", "head", "trace"}
)

# YAML key at indentation level 2 (path entry) or 4 (operation)
_YAML_KEY_RE: re.Pattern[str] = re.compile(r"^( *)(\S[^:]*?):\s*$", re.MULTILINE)


def _json_to_yaml(content: str) -> str:
    """Return a JSON spec as YAML in the layout the splitter reads; keep other text as it is."""
    if not content.lstrip("\ufeff \t\r\n").startswith("{"):
        return content
    try:
        spec = json.loads(content.lstrip("\ufeff"))
    except (ValueError, RecursionError):
        return content
    return str(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=1000))


def _split_openapi(
    content: str,
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """Lightweight OpenAPI splitter: one chunk per operation + a preamble chunk.

    Parses the YAML structure by scanning indented key patterns rather than
    importing a full YAML parser, so it handles very large specs without
    loading the entire document into memory.

    The preamble chunk contains ``info``, ``servers``, and ``components``
    sections.  Each operation chunk contains the path, method, operationId,
    summary, parameter names, and response codes extracted as plain text.
    """
    lines = content.splitlines(keepends=True)
    result: list[tuple[str, tuple[str, ...]]] = []

    # Identify top-level keys (0-indent)
    top_level: list[tuple[int, str]] = []  # (line_index, key)
    for i, line in enumerate(lines):
        m = re.match(r"^(\w[\w-]*):", line)
        if m:
            top_level.append((i, m.group(1)))

    # Collect preamble keys (everything except 'paths')
    preamble_lines: list[str] = []
    paths_start: int | None = None

    for idx, (line_idx, key) in enumerate(top_level):
        if key == "paths":
            paths_start = line_idx
        else:
            end_line = top_level[idx + 1][0] if idx + 1 < len(top_level) else len(lines)
            preamble_lines.extend(lines[line_idx:end_line])

    if preamble_lines:
        preamble_text = "".join(preamble_lines).strip()
        result.extend(_oversized_split(preamble_text, ("OpenAPI Preamble",), max_tokens))

    if paths_start is None:
        return result

    # Find path entries (indented 2 spaces) and operations (indented 4 spaces)
    current_path: str = ""
    current_op_lines: list[str] = []
    current_op_heading: tuple[str, ...] = ()

    paths_end = (
        top_level[[k for k, (_, key) in enumerate(top_level) if key == "paths"][0] + 1][0]
        if any(key == "paths" for _, key in top_level)
        and [k for k, (_, key) in enumerate(top_level) if key == "paths"][0] + 1 < len(top_level)
        else len(lines)
    )

    def _flush_op() -> None:
        if current_op_lines:
            text = "".join(current_op_lines).strip()
            if text:
                result.extend(_oversized_split(text, current_op_heading, max_tokens))

    for line in lines[paths_start:paths_end]:
        # Path entry: "  /some/path:"
        path_m = re.match(r"^  (/[^:]*):$", line)
        if path_m:
            _flush_op()
            current_path = path_m.group(1)
            current_op_lines = [line]
            current_op_heading = ()
            continue

        # HTTP method: "    get:" etc.
        op_m = re.match(r"^    (\w+):\s*$", line)
        if op_m and op_m.group(1).lower() in _HTTP_METHODS:
            _flush_op()
            method = op_m.group(1).upper()
            current_op_heading = (f"{method} {current_path}",)
            current_op_lines = [f"Path: {current_path}\nMethod: {method}\n", line]
            continue

        if current_op_lines:
            current_op_lines.append(line)

    _flush_op()
    return result


# ---------------------------------------------------------------------------
# Helpers: oversized splitting and overlap
# ---------------------------------------------------------------------------


def _count_tokens(text: str) -> int:
    """Fast word-count–based token estimate: words × 4/3."""
    return len(text.split()) * 4 // 3


def _split_blocks_preserving_fences(text: str) -> list[str]:
    """Split *text* on blank lines while keeping fenced code blocks intact."""
    blocks: list[str] = []
    current_lines: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                if current_lines:
                    block = "\n".join(current_lines).strip()
                    if block:
                        blocks.append(block)
                    current_lines = []
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                current_lines.append(line)
                continue
            if (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and line[m.end() :].strip() == ""
            ):
                current_lines.append(line)
                blocks.append("\n".join(current_lines).strip())
                current_lines = []
                in_fence = False
                continue

        if in_fence:
            current_lines.append(line)
        elif not line.strip():
            if current_lines:
                block = "\n".join(current_lines).strip()
                if block:
                    blocks.append(block)
                current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        block = "\n".join(current_lines).strip()
        if block:
            blocks.append(block)

    return blocks


def _is_fenced_block(text: str) -> bool:
    """Return True if *text* begins with a Markdown code fence."""
    return _FENCE_RE.match(text) is not None


def _oversized_split(
    text: str,
    heading_path: tuple[str, ...],
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """Split *text* if it exceeds *max_tokens*, preserving code block integrity.

    Splitting order:
    1. If text fits, return as-is.
    2. Split on blank lines (paragraph boundaries), keeping fenced blocks atomic.
    3. Split oversized non-code paragraphs on word boundaries.

    Code blocks (fenced with ``` or ~~~) are never broken mid-block.
    """
    if _count_tokens(text) <= max_tokens:
        return [(text, heading_path)] if text.strip() else []

    # Try paragraph/block splitting first while keeping fenced blocks intact
    paragraphs = _split_blocks_preserving_fences(text)
    chunks = _merge_paragraphs(paragraphs, heading_path, max_tokens)
    if chunks:
        return chunks

    # Fallback: word splitting
    return _word_split(text, heading_path, max_tokens)


def _merge_paragraphs(
    paragraphs: list[str],
    heading_path: tuple[str, ...],
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """Greedily merge paragraphs into chunks up to *max_tokens*."""
    result: list[tuple[str, tuple[str, ...]]] = []
    current_parts: list[str] = []
    current_tokens = 0

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        para_tokens = _count_tokens(para)
        if current_tokens + para_tokens > max_tokens and current_parts:
            result.append(("\n\n".join(current_parts), heading_path))
            current_parts = []
            current_tokens = 0
        if para_tokens > max_tokens:
            if current_parts:
                result.append(("\n\n".join(current_parts), heading_path))
                current_parts = []
                current_tokens = 0
            if _is_fenced_block(para):
                # Never split a fenced code block mid-block
                result.append((para, heading_path))
            else:
                result.extend(_word_split(para, heading_path, max_tokens))
        else:
            current_parts.append(para)
            current_tokens += para_tokens

    if current_parts:
        result.append(("\n\n".join(current_parts), heading_path))

    return result


def _word_split(
    text: str,
    heading_path: tuple[str, ...],
    max_tokens: int,
) -> list[tuple[str, tuple[str, ...]]]:
    """Split *text* on word boundaries up to *max_tokens* per chunk."""
    words = text.split()
    # Approx words per chunk: max_tokens / (4/3) = max_tokens * 3/4
    words_per_chunk = max(1, max_tokens * 3 // 4)
    result: list[tuple[str, tuple[str, ...]]] = []
    for i in range(0, len(words), words_per_chunk):
        chunk_text = " ".join(words[i : i + words_per_chunk])
        if chunk_text.strip():
            result.append((chunk_text, heading_path))
    return result


def _assign_overlap_and_ordinals(
    raw: list[tuple[str, tuple[str, ...]]],
    overlap_tokens: int,
) -> list[Chunk]:
    """Add trailing overlap from each chunk into the start of the next.

    Returns finalized ``Chunk`` objects with ``ordinal`` and ``token_count``
    set, skipping any that are blank after overlap injection.
    """
    if not raw:
        return []

    result: list[Chunk] = []
    for i, (text, heading_path) in enumerate(raw):
        # Prepend tail of previous chunk as overlap context
        if i > 0 and overlap_tokens > 0:
            prev_words = raw[i - 1][0].split()
            overlap_word_count = max(1, overlap_tokens * 3 // 4)
            overlap_tail = prev_words[-overlap_word_count:]
            if overlap_tail:
                text = " ".join(overlap_tail) + "\n" + text

        text = text.strip()
        if not text:
            continue

        result.append(
            Chunk(
                text=text,
                heading_path=heading_path,
                ordinal=len(result),
                token_count=_count_tokens(text),
            )
        )

    return result


# ---------------------------------------------------------------------------
# Convenience: split a Sequence of strings (for testing)
# ---------------------------------------------------------------------------


def chunk_texts(
    texts: Sequence[str],
    doc_type: DocType = DocType.GUIDE,
    *,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Chunk each string independently and return a flat list.

    Useful in tests that want to inspect the raw split of several short
    documents without constructing full document objects.
    """
    result: list[Chunk] = []
    base_ordinal = 0
    for text in texts:
        chunks = chunk_document(
            text, doc_type, max_tokens=max_tokens, overlap_tokens=overlap_tokens
        )
        for chunk in chunks:
            result.append(
                Chunk(
                    text=chunk.text,
                    heading_path=chunk.heading_path,
                    ordinal=base_ordinal + chunk.ordinal,
                    token_count=chunk.token_count,
                )
            )
        base_ordinal += len(chunks)
    return result
