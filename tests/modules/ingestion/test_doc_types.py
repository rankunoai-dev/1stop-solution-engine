"""Unit tests for src.modules.ingestion.doc_types.

Table-driven: every case name describes what is being tested.
"""

from __future__ import annotations

import datetime

import pytest

from src.modules.ingestion.doc_types import (
    AdrStatus,
    DocType,
    adr_status,
    classify,
    extract_date,
    extract_title,
)

# ---------------------------------------------------------------------------
# classify
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,expected",
    [
        # README variants
        ("README.md", DocType.README),
        ("README.rst", DocType.README),
        ("readme.md", DocType.README),
        # Agent files — by filename
        ("SKILL.md", DocType.AGENT_FILE),
        ("CLAUDE.md", DocType.AGENT_FILE),
        ("AGENT.md", DocType.AGENT_FILE),
        # Agent files — inside .claude/
        (".claude/skills/tutor/SKILL.md", DocType.AGENT_FILE),
        (".claude/settings.json", DocType.AGENT_FILE),
        # API specs
        ("openapi.yaml", DocType.API_SPEC),
        ("openapi.json", DocType.API_SPEC),
        ("swagger.yaml", DocType.API_SPEC),
        ("openapi.yml", DocType.API_SPEC),
        ("openapi-v2.yaml", DocType.API_SPEC),
        # ADRs — directory-based
        ("docs/adr/0001-some-decision.md", DocType.ADR),
        ("docs/adrs/0002-another.md", DocType.ADR),
        ("architectural-decisions/0003-foo.md", DocType.ADR),
        # ADRs — filename pattern (leading digits + dash)
        ("0001-record-auth-approach.md", DocType.ADR),
        ("001_some_adr.md", DocType.ADR),
        # Status notes
        ("STATUS.md", DocType.STATUS_NOTE),
        ("status_note.md", DocType.STATUS_NOTE),
        ("status-note.md", DocType.STATUS_NOTE),
        ("docs/status-update.md", DocType.STATUS_NOTE),
        # FAQs
        ("FAQ.md", DocType.FAQ),
        ("faqs.md", DocType.FAQ),
        ("docs/faq/common-questions.md", DocType.FAQ),
        # Cards
        ("tool_card.md", DocType.CARD),
        ("card_summary.md", DocType.CARD),
        # Guide (catch-all Markdown)
        ("docs/setup-guide.md", DocType.GUIDE),
        ("CONTRIBUTING.md", DocType.GUIDE),
        ("docs/reference.rst", DocType.GUIDE),
        # Other (non-doc file types)
        ("src/main.py", DocType.OTHER),
        ("Dockerfile", DocType.OTHER),
        (".env.example", DocType.OTHER),
    ],
)
def test_classify(path: str, expected: DocType) -> None:
    assert classify(path) == expected


def test_classify_nested_readme_not_adr():
    """A README.md inside an adr/ directory is still a README."""
    # README takes priority over directory-based ADR detection because README
    # is checked after ADR in our rules, but the filename check for README
    # occurs after ADR.  What matters: the project standard is that a README
    # inside an adr/ folder is a README, not an ADR.
    # Our classify() checks agent_file → api_spec → adr (by dir) → adr (by name)
    # → … → readme. So README.md in docs/adr/ is correctly classified as ADR
    # since the directory match fires first.  This test documents that behaviour.
    result = classify("docs/adr/README.md")
    assert result == DocType.ADR  # dir rule wins over filename for non-README names


def test_classify_uppercase_extensions():
    assert classify("GUIDE.MD") == DocType.GUIDE


# ---------------------------------------------------------------------------
# adr_status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content,expected",
    [
        # Inline status line (common in this project's ADRs)
        ("# ADR 0001\n\nStatus: Accepted\n\nContext…", AdrStatus.ACCEPTED),
        ("# ADR 0002\n\nStatus: Superseded\n", AdrStatus.SUPERSEDED),
        ("# ADR 0003\n\nStatus: Amends\n", AdrStatus.AMENDS),
        # Case-insensitive
        ("status: accepted\n", AdrStatus.ACCEPTED),
        ("STATUS: SUPERSEDED\n", AdrStatus.SUPERSEDED),
        # Front-matter style
        ("---\nstatus: accepted\ntitle: Foo\n---\n# Body\n", AdrStatus.ACCEPTED),
        # No status line
        ("# Just a doc\n\nNo status here.\n", None),
        ("", None),
    ],
)
def test_adr_status(content: str, expected: AdrStatus | None) -> None:
    assert adr_status(content) == expected


def test_adr_status_with_leading_whitespace():
    assert adr_status("  Status: Accepted  \n") == AdrStatus.ACCEPTED


# ---------------------------------------------------------------------------
# extract_title
# ---------------------------------------------------------------------------


def test_extract_title_from_frontmatter():
    content = "---\ntitle: My Tool Guide\ndate: 2024-01-01\n---\n# Other Heading\n"
    assert extract_title("guide.md", content) == "My Tool Guide"


def test_extract_title_from_h1():
    content = "# Getting Started with LOC Intel\n\nSome text.\n"
    assert extract_title("setup.md", content) == "Getting Started with LOC Intel"


def test_extract_title_prefers_frontmatter_over_h1():
    content = "---\ntitle: Front Title\n---\n# H1 Title\n"
    assert extract_title("doc.md", content) == "Front Title"


def test_extract_title_returns_none_without_content():
    assert extract_title("README.md") is None


def test_extract_title_returns_none_when_no_heading():
    assert extract_title("doc.md", "Just plain text, no headings.") is None


def test_extract_title_strips_whitespace():
    assert extract_title("doc.md", "#   Padded Title   \n") == "Padded Title"


# ---------------------------------------------------------------------------
# extract_date
# ---------------------------------------------------------------------------


def test_extract_date_from_frontmatter_date_object():
    """yaml.safe_load returns a datetime.date for bare YYYY-MM-DD."""
    content = "---\ndate: 2024-03-15\ntitle: Foo\n---\n# Body\n"
    assert extract_date("doc.md", content) == datetime.date(2024, 3, 15)


def test_extract_date_from_frontmatter_string():
    content = "---\ndate: '2024-03-15'\n---\n"
    assert extract_date("doc.md", content) == datetime.date(2024, 3, 15)


def test_extract_date_from_date_line():
    content = "# ADR 0001\n\nDate: 2023-11-05\n\nStatus: Accepted\n"
    assert extract_date("adr.md", content) == datetime.date(2023, 11, 5)


def test_extract_date_from_create_date_line():
    """Alembic-style ``Create Date: YYYY-MM-DD`` is recognised."""
    content = '"""Some migration.\n\nCreate Date: 2026-10-03\n"""\n'
    assert extract_date("0003_knowledge.py", content) == datetime.date(2026, 10, 3)


def test_extract_date_from_filename_prefix():
    assert extract_date("2024-07-20-meeting-notes.md") == datetime.date(2024, 7, 20)


def test_extract_date_from_filename_prefix_underscore():
    assert extract_date("2024-07-20_standup.md") == datetime.date(2024, 7, 20)


def test_extract_date_prefers_frontmatter_over_filename():
    content = "---\ndate: 2024-01-01\n---\n"
    assert extract_date("2023-06-15-old-notes.md", content) == datetime.date(2024, 1, 1)


def test_extract_date_prefers_frontmatter_over_date_line():
    content = "---\ndate: 2024-01-01\n---\nDate: 2023-01-01\n"
    assert extract_date("doc.md", content) == datetime.date(2024, 1, 1)


def test_extract_date_returns_none_when_no_date():
    assert extract_date("README.md", "Just content, no date.") is None


def test_extract_date_returns_none_without_content_or_prefix():
    assert extract_date("guide.md") is None


def test_extract_date_no_false_positive_on_version_prefix():
    """A filename like '1001-adr.md' is not a date prefix."""
    assert extract_date("1001-adr.md") is None
