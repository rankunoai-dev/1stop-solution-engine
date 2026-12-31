"""Document classification, title and date extraction for the ingestion pipeline.

Each file fetched from a source is classified into a ``DocType`` that matches
the CHECK constraint on ``onestop.documents.doc_type`` (migration 0003).  The
classifier uses path heuristics first and can optionally inspect content.

ADR status is extracted from a separate function so the caller decides whether
to fetch the full content or skip it for non-ADR documents.

Title and date extraction follows a priority chain:
  1. YAML front-matter (``title:`` / ``date:`` keys)
  2. Content patterns (first ``# Heading`` / ``Date:`` line / filename prefix)
  3. ``None`` — caller supplies a fallback (e.g. the commit date)
"""

from __future__ import annotations

import datetime
import fnmatch
import re
from enum import StrEnum
from pathlib import PurePosixPath

import yaml

__all__ = [
    "AdrStatus",
    "DocType",
    "adr_status",
    "classify",
    "extract_date",
    "extract_title",
]


# ---------------------------------------------------------------------------
# Enums — values must match the DB CHECK constraint in migration 0003
# ---------------------------------------------------------------------------


class DocType(StrEnum):
    """Document category stored in ``onestop.documents.doc_type``."""

    README = "readme"
    GUIDE = "guide"
    ADR = "adr"
    STATUS_NOTE = "status_note"
    AGENT_FILE = "agent_file"
    API_SPEC = "api_spec"
    FAQ = "faq"
    CARD = "card"
    OTHER = "other"


class AdrStatus(StrEnum):
    """ADR lifecycle status stored in ``onestop.documents.adr_status``."""

    ACCEPTED = "accepted"
    SUPERSEDED = "superseded"
    AMENDS = "amends"


# ---------------------------------------------------------------------------
# Path-pattern constants
# ---------------------------------------------------------------------------

# Filenames (case-insensitive) → agent_file
_AGENT_FILENAMES: frozenset[str] = frozenset(
    {"skill.md", "claude.md", "agent.md", "agents.md", "agent.yaml", "agent.json"}
)

# Directory prefixes → agent_file (e.g. ".claude/skills/…")
_AGENT_DIR_PREFIXES: tuple[str, ...] = (".claude/",)

# Filename globs → api_spec
_API_SPEC_GLOBS: tuple[str, ...] = (
    "openapi.yaml",
    "openapi.json",
    "openapi.yml",
    "swagger.yaml",
    "swagger.json",
    "swagger.yml",
    "openapi-*.yaml",
    "openapi-*.json",
)

# Path segments that indicate an ADR directory
_ADR_DIR_SEGMENTS: frozenset[str] = frozenset({"adr", "adrs", "architectural-decisions"})

# ADR filename pattern: starts with one or more digits then a dash
_ADR_FILENAME_RE: re.Pattern[str] = re.compile(r"^\d{1,4}[-_].+\.(md|rst)$", re.IGNORECASE)

# Status-note filenames / path fragments
_STATUS_NOTE_NAMES: frozenset[str] = frozenset(
    {"status.md", "status_note.md", "status-note.md", "statusnote.md"}
)
_STATUS_NOTE_PATH_RE: re.Pattern[str] = re.compile(
    r"status[_-]note|status[_-]update|(?:^|/)fixes[_-]|[_-]status(?:[_.-]|$)|"
    r"(?:^|/)implementation[_-]|(?:^|/)phase[_-]",
    re.IGNORECASE,
)

# FAQ globs
_FAQ_GLOBS: tuple[str, ...] = ("faq.md", "faqs.md", "faq.rst", "frequently-asked-questions.md")
_FAQ_PATH_RE: re.Pattern[str] = re.compile(r"(?:^|/)faq", re.IGNORECASE)

# Card filename fragments
_CARD_NAME_RE: re.Pattern[str] = re.compile(r"tool[_-]card|^card[_-]", re.IGNORECASE)

# README filenames
_README_NAMES: frozenset[str] = frozenset(
    {"readme.md", "readme.rst", "readme.txt", "readme", "readme.adoc"}
)

# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def classify(path: str, content: str | None = None) -> DocType:
    """Return the ``DocType`` for a repository file at *path*.

    Rules are applied top-to-bottom; the first match wins.

    Args:
        path: Repository-relative path using forward slashes (e.g.
            ``"docs/adr/0001-some-decision.md"``).
        content: Optional file content for fallback disambiguation.  Not
            currently used for classification but reserved for future rules.

    Returns:
        A :class:`DocType` value matching the DB constraint in migration 0003.
    """
    _ = content  # reserved for future content-based rules
    norm = path.replace("\\", "/").lstrip("/")
    filename = PurePosixPath(norm).name.lower()
    parts = norm.split("/")

    # 1. Agent files: special operational files the assistant reads at runtime
    if filename in _AGENT_FILENAMES:
        return DocType.AGENT_FILE
    if any(norm.startswith(prefix) for prefix in _AGENT_DIR_PREFIXES):
        return DocType.AGENT_FILE

    # 2. API spec
    if any(fnmatch.fnmatch(filename, pat) for pat in _API_SPEC_GLOBS):
        return DocType.API_SPEC

    # 3. ADR: lives in an adr/ directory or follows the NNN-title.md naming convention
    if any(seg.lower() in _ADR_DIR_SEGMENTS for seg in parts[:-1]):
        return DocType.ADR
    if _ADR_FILENAME_RE.match(filename):
        return DocType.ADR

    # 4. Status note
    if filename in _STATUS_NOTE_NAMES:
        return DocType.STATUS_NOTE
    if _STATUS_NOTE_PATH_RE.search(norm):
        return DocType.STATUS_NOTE

    # 5. FAQ
    if any(fnmatch.fnmatch(filename, pat) for pat in _FAQ_GLOBS):
        return DocType.FAQ
    if _FAQ_PATH_RE.search(norm):
        return DocType.FAQ

    # 6. Card
    if _CARD_NAME_RE.search(filename):
        return DocType.CARD

    # 7. README
    if filename in _README_NAMES:
        return DocType.README

    # 8. Any other document → guide
    if filename.endswith((".md", ".rst", ".adoc", ".txt", ".docx", ".pptx", ".pdf", ".xlsx")):
        return DocType.GUIDE

    # 9. Anything else
    return DocType.OTHER


# ---------------------------------------------------------------------------
# ADR status
# ---------------------------------------------------------------------------

# Matches "Status: Accepted" anywhere in the first 60 lines,
# including front-matter and the usual "## Status" section body.
_STATUS_RE: re.Pattern[str] = re.compile(
    r"^\s*status\s*:\s*(?P<value>accepted|superseded|amends)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def adr_status(content: str) -> AdrStatus | None:
    """Extract the ADR lifecycle status from document *content*.

    Searches for ``Status: <value>`` anywhere in the text (YAML front-matter,
    Markdown body, or a ``## Status`` section).

    Args:
        content: Raw document text.

    Returns:
        An :class:`AdrStatus` or ``None`` if no recognised status line is found.
    """
    m = _STATUS_RE.search(content)
    if not m:
        return None
    return AdrStatus(m.group("value").lower())


# ---------------------------------------------------------------------------
# Title extraction
# ---------------------------------------------------------------------------

_H1_RE: re.Pattern[str] = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_FRONTMATTER_RE: re.Pattern[str] = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _parse_frontmatter(content: str) -> dict[str, object]:
    """Return the YAML front-matter dict, or ``{}`` if absent or unparseable."""
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return {}
    try:
        result = yaml.safe_load(m.group(1))
        return result if isinstance(result, dict) else {}
    except yaml.YAMLError:
        return {}


def extract_title(path: str, content: str | None = None) -> str | None:
    """Extract a human-readable title for the document.

    Priority:
      1. ``title:`` key in YAML front-matter
      2. First ``# Heading`` in Markdown content
      3. ``None`` (caller may fall back to the filename stem)

    Args:
        path: Repository-relative path (used only for future fallback; not
            currently used when content is provided).
        content: Raw document text.

    Returns:
        A string title, or ``None``.
    """
    _ = path
    if content:
        fm = _parse_frontmatter(content)
        if "title" in fm and isinstance(fm["title"], str):
            return fm["title"].strip()
        m = _H1_RE.search(content)
        if m:
            return m.group(1).strip()
    return None


# ---------------------------------------------------------------------------
# Date extraction
# ---------------------------------------------------------------------------

# ISO date in front-matter or "Date: YYYY-MM-DD" lines (incl. Alembic-style)
_DATE_LINE_RE: re.Pattern[str] = re.compile(
    r"(?:^|create\s+)date\s*:\s*(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE | re.MULTILINE,
)

# Filename prefix: YYYY-MM-DD-rest.md  or  YYYY-MM-DD_rest.md
_DATE_PREFIX_RE: re.Pattern[str] = re.compile(r"^(\d{4}-\d{2}-\d{2})[_-]")


def extract_date(path: str, content: str | None = None) -> datetime.date | None:
    """Extract the document date.

    Priority:
      1. ``date:`` key in YAML front-matter (accepts a ``datetime.date``,
         ``datetime.datetime``, or an ISO-8601 string)
      2. ``Date: YYYY-MM-DD`` or ``Create Date: YYYY-MM-DD`` line in content
      3. ``YYYY-MM-DD`` prefix in the filename (e.g. meeting notes)
      4. ``None`` — caller should supply the VCS commit date

    Args:
        path: Repository-relative path.
        content: Raw document text.

    Returns:
        A :class:`datetime.date`, or ``None``.
    """
    if content:
        fm = _parse_frontmatter(content)
        if "date" in fm:
            raw = fm["date"]
            if isinstance(raw, datetime.date):
                # yaml.safe_load returns datetime.date for bare YYYY-MM-DD
                return (
                    raw
                    if isinstance(raw, datetime.date) and not isinstance(raw, datetime.datetime)
                    else raw.date()
                )
            if isinstance(raw, str):
                try:
                    return datetime.date.fromisoformat(raw[:10])
                except ValueError:
                    pass

        m = _DATE_LINE_RE.search(content)
        if m:
            try:
                return datetime.date.fromisoformat(m.group(1))
            except ValueError:
                pass

    filename = PurePosixPath(path.replace("\\", "/")).name
    m2 = _DATE_PREFIX_RE.match(filename)
    if m2:
        try:
            return datetime.date.fromisoformat(m2.group(1))
        except ValueError:
            pass

    return None
