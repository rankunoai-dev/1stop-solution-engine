"""Tool-registry parser for CSV text and Excel files (R1.2)."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from src.core.errors import IntegrationError

__all__ = [
    "RegistryParseResult",
    "RegistryRow",
    "parse_github_repo",
    "parse_registry_csv",
    "slugify_tool_name",
    "xlsx_to_csv",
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


def parse_github_repo(value: str) -> str | None:
    """Return ``owner/repo`` from a GitHub address or short name, else ``None``."""
    match = _REPO_RE.match(value.strip())
    return match.group("repo") if match else None


def xlsx_to_csv(data: bytes) -> str:
    """Return the first sheet of an Excel file as CSV text."""
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise IntegrationError("gdrive", f"The file is not a readable Excel file: {exc}") from exc
    try:
        out = io.StringIO()
        writer = csv.writer(out)
        for row in workbook.worksheets[0].iter_rows(values_only=True):
            if any(cell is not None for cell in row):
                writer.writerow(["" if cell is None else cell for cell in row])
        return out.getvalue()
    finally:
        workbook.close()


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


# What people call the columns, written as ``_column_key`` returns them.
_COLUMNS: dict[str, tuple[str, ...]] = {
    "row_key": ("rowkey", "toolid", "id"),
    "name": ("name", "toolname", "tool", "utilityname", "utility"),
    "summary": ("summary", "description", "problemstatement", "problem"),
    "repo": ("repo", "githubrepo", "repourl", "repository", "githuburl", "github"),
    "author_name": ("authorname", "author", "ownername", "owner"),
    "author_email": ("authoremail", "owneremail", "email"),
}


def _column_key(header: str) -> str:
    return re.sub(r"[\s_-]+", "", header.replace("\ufeff", "").lower())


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

    Column names ignore case, spaces, hyphens and underscores, and the common
    names in ``_COLUMNS`` are understood.  Only the tool name is required.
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
            _column_key(k): (v.strip() if isinstance(v, str) else None)
            for k, v in raw_row.items()
            if k is not None
        }
        name = _first_present(normalised, *_COLUMNS["name"])
        if not name:
            result.issues.append(f"Row {idx}: missing tool name; skipped.")
            continue

        slug = slugify_tool_name(_first_present(normalised, "slug") or name)
        if slug in seen_slugs:
            result.issues.append(f"Row {idx}: duplicate slug '{slug}'; skipped.")
            continue
        seen_slugs.add(slug)
        row_key = _first_present(normalised, *_COLUMNS["row_key"]) or slug

        raw_repo = _first_present(normalised, *_COLUMNS["repo"])
        repo = parse_github_repo(raw_repo) if raw_repo else None
        if raw_repo and repo is None:
            result.issues.append(f"Row {idx}: '{raw_repo}' is not a GitHub repo; ignored.")
        branch = _first_present(normalised, "branch") or None
        raw_status = _first_present(normalised, "status")
        status = _STATUSES.get(re.sub(r"[\s-]+", "_", raw_status.lower()))
        if raw_status and status is None:
            result.issues.append(f"Row {idx}: unknown status '{raw_status}'; ignored.")
        summary = _first_present(normalised, *_COLUMNS["summary"]) or None
        author_name = _first_present(normalised, *_COLUMNS["author_name"]) or None
        author_email = _first_present(normalised, *_COLUMNS["author_email"]).lower() or None
        maintainer_email = _first_present(normalised, "maintaineremail").lower() or None
        raw_stable = _first_present(normalised, "isstable", "stable")
        is_stable = _parse_bool(raw_stable) if raw_stable else None

        result.rows.append(
            RegistryRow(
                row_key=row_key,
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
