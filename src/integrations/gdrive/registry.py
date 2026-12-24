"""Google Drive tool-registry parser and protocol (R1.2).

Parses exported spreadsheet CSV rows into validated :class:`RegistryRow`
entries without pulling in heavy Google SDK dependencies at import time.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

__all__ = [
    "RegistryParseResult",
    "RegistryRow",
    "RegistrySource",
    "parse_registry_csv",
    "slugify_tool_name",
]

_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")
_REPO_RE = re.compile(
    r"^(?:(?:https?://|ssh://)?(?:git@)?(?:www\.)?github\.com[/:])?"
    r"(?P<repo>[A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?(?:/.*)?$"
)

# Words people use in the sheet -> the values the ``tools`` table accepts.
_STATUSES = {
    "active": "active",
    "live": "active",
    "production": "active",
    "in_development": "in_development",
    "development": "in_development",
    "dev": "in_development",
    "wip": "in_development",
    "in_progress": "in_development",
    "beta": "in_development",
    "deprecated": "deprecated",
    "archived": "archived",
    "retired": "archived",
}


def slugify_tool_name(name: str) -> str:
    """Convert a human tool name into a lowercase hyphenated slug."""
    cleaned = _NON_SLUG_RE.sub("-", name.strip().lower()).strip("-")
    return cleaned or "unnamed-tool"


@dataclass(frozen=True)
class RegistryRow:
    """One validated row from the shared tool registry spreadsheet.

    ``None`` means the cell was blank, so a sync keeps the stored value.
    """

    row_key: str
    slug: str
    name: str
    summary: str | None = None
    repo: str | None = None
    branch: str | None = None
    status: str | None = None
    is_stable: bool | None = None
    author_name: str | None = None
    author_email: str | None = None
    maintainer_email: str | None = None


@dataclass
class RegistryParseResult:
    """Output of :func:`parse_registry_csv`."""

    rows: list[RegistryRow] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@runtime_checkable
class RegistrySource(Protocol):
    """Abstraction over a remote registry spreadsheet (Drive, fixture, etc.)."""

    def fetch_csv(self) -> str:
        """Return the raw UTF-8 CSV contents of the registry sheet."""
        ...


def _first_present(raw: dict[str, str | None], *keys: str) -> str:
    for key in keys:
        val = raw.get(key)
        if val is not None and val.strip():
            return val.strip()
    return ""


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "y", "stable"}


def parse_registry_csv(csv_text: str) -> RegistryParseResult:
    """Parse registry CSV text into validated rows and human-readable issues.

    Required column: ``name`` (or ``tool_name``).
    Optional columns: ``slug``, ``summary`` / ``description``, ``repo`` /
    ``github_repo``, ``branch``, ``status``, ``is_stable`` / ``stable``,
    ``author_name``, ``author_email``, ``maintainer_email``.
    """
    result = RegistryParseResult()
    if not csv_text.strip():
        return result

    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        result.issues.append("CSV is missing a header row.")
        return result

    seen_slugs: set[str] = set()
    for idx, raw_row in enumerate(reader, start=2):
        normalised: dict[str, str | None] = {
            k.strip().lower(): (v.strip() if isinstance(v, str) else None)
            for k, v in raw_row.items()
            if k is not None
        }
        name = _first_present(normalised, "name", "tool_name")
        if not name:
            result.issues.append(f"Row {idx}: missing tool name; skipped.")
            continue

        slug = slugify_tool_name(_first_present(normalised, "slug") or name)
        if slug in seen_slugs:
            result.issues.append(f"Row {idx}: duplicate slug '{slug}'; skipped.")
            continue
        seen_slugs.add(slug)

        raw_repo = _first_present(normalised, "repo", "github_repo")
        match = _REPO_RE.match(raw_repo) if raw_repo else None
        repo = match.group("repo") if match else None
        if raw_repo and repo is None:
            result.issues.append(f"Row {idx}: '{raw_repo}' is not a GitHub repo; ignored.")
        branch = _first_present(normalised, "branch") or None
        raw_status = _first_present(normalised, "status")
        status = _STATUSES.get(re.sub(r"[\s-]+", "_", raw_status.lower()))
        if raw_status and status is None:
            result.issues.append(f"Row {idx}: unknown status '{raw_status}'; ignored.")
        summary = _first_present(normalised, "summary", "description") or None
        author_name = _first_present(normalised, "author_name") or None
        author_email = _first_present(normalised, "author_email").lower() or None
        maintainer_email = _first_present(normalised, "maintainer_email").lower() or None
        raw_stable = _first_present(normalised, "is_stable", "stable")
        is_stable = _parse_bool(raw_stable) if raw_stable else None

        result.rows.append(
            RegistryRow(
                row_key=slug,
                slug=slug,
                name=name,
                summary=summary,
                repo=repo,
                branch=branch,
                status=status,
                is_stable=is_stable,
                author_name=author_name,
                author_email=author_email,
                maintainer_email=maintainer_email,
            )
        )

    return result
