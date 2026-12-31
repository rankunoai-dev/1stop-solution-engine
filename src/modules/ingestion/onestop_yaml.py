"""Parse and apply the ``1stop.yaml`` per-repository configuration.

A tool repository may place a ``1stop.yaml`` file in its root to control how
1Stop indexes its content.  The ingestion pipeline reads it once per sync and
stores it on ``sources.onestop_yaml`` so the chunker and the secret gate can
apply the same rules without re-parsing.

Glob matching uses a recursive segment-by-segment algorithm that correctly
handles ``**`` (zero or more directory components) as well as the standard
``*`` (any chars except ``/``) and ``?`` (one char except ``/``) wildcards.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Self

import yaml
from pydantic import Field, ValidationError

from src.core.schemas import StrictModel

__all__ = ["INDEX_DOCUMENT_RE", "OneStopYaml", "ParseError", "is_index_document"]

# Also used in SQL, so keep to what Python and Postgres both understand.
INDEX_DOCUMENT_RE = r"^1stop\.(md|rst|txt|docx|pptx|pdf|xlsx)$"


class ParseError(Exception):
    """Raised when ``1stop.yaml`` cannot be parsed or fails validation."""


class OneStopYaml(StrictModel):
    """Validated representation of a ``1stop.yaml`` file.

    Missing keys default to their listed defaults, so a repository only needs to
    name what it wants to change.
    """

    include: list[str] = [
        "**/*.md",
        "**/*.rst",
        "**/*.docx",
        "**/*.pptx",
        "**/*.pdf",
        "**/*.xlsx",
        "docs/**/*.txt",
        "openapi.yaml",
        "openapi.json",
        "openapi.yml",
        "swagger.yaml",
        "swagger.json",
    ]
    exclude: list[str] = []
    authoritative: list[str] = []
    restricted: list[str] = []
    routes: dict[str, str] = Field(default_factory=dict)
    stable: bool | None = None

    @classmethod
    def from_text(cls, text: str) -> Self:
        """Parse YAML text and return a validated ``OneStopYaml``.

        Raises:
            ParseError: if the text is not valid YAML or fails field validation.
        """
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            raise ParseError(f"invalid YAML in 1stop.yaml: {exc}") from exc
        if not isinstance(data, dict):
            raise ParseError("1stop.yaml must be a YAML mapping, not a scalar or list")
        try:
            return cls(**data)
        except ValidationError as exc:
            raise ParseError(f"1stop.yaml validation failed: {exc}") from exc

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def should_index(self, path: str) -> bool:
        """Return True if *path* should be ingested.

        A path is ingested when it matches at least one ``include`` pattern and
        does *not* match any ``exclude`` pattern.  Exclusion takes precedence.
        The index document needs no ``include`` pattern.
        """
        if self.is_excluded(path):
            return False
        return is_index_document(path) or any(_match_glob(path, pat) for pat in self.include)

    def is_excluded(self, path: str) -> bool:
        """Return True if *path* matches an ``exclude`` glob pattern."""
        return any(_match_glob(path, pat) for pat in self.exclude)

    def is_authoritative(self, path: str) -> bool:
        """Return True if *path* matches an ``authoritative`` glob pattern."""
        return any(_match_glob(path, pat) for pat in self.authoritative)

    def is_restricted(self, path: str) -> bool:
        """Return True if *path* matches a ``restricted`` glob pattern."""
        return any(_match_glob(path, pat) for pat in self.restricted)


def is_index_document(path: str) -> bool:
    """Return True for ``1stop.md`` at the top: the owner's introduction to the tool."""
    return re.fullmatch(INDEX_DOCUMENT_RE, path.lower()) is not None


# ---------------------------------------------------------------------------
# Internal: glob matching
# ---------------------------------------------------------------------------


def _match_glob(path: str, pattern: str) -> bool:
    """Return True if *path* matches the **-aware glob *pattern*.

    Segments are compared with ``fnmatch.fnmatch`` so ``*`` and ``?`` work as
    usual within a single directory component.  ``**`` matches zero or more
    directory components.  Upper and lower case are the same, so ``*.pdf`` also
    finds ``REPORT.PDF``.
    """
    path = path.replace("\\", "/").strip("/").lower()
    pattern = pattern.replace("\\", "/").strip("/").lower()
    return _seg_match(path.split("/"), pattern.split("/"))


def _seg_match(path_parts: list[str], pat_parts: list[str]) -> bool:
    """Recursive segment-by-segment glob matcher."""
    if not pat_parts:
        return not path_parts
    if pat_parts[0] == "**":
        # ** consumes zero path segments …
        if _seg_match(path_parts, pat_parts[1:]):
            return True
        # … or one, then tries again with the same **
        if path_parts:
            return _seg_match(path_parts[1:], pat_parts)
        return False
    if not path_parts:
        return False
    return fnmatch.fnmatchcase(path_parts[0], pat_parts[0]) and _seg_match(
        path_parts[1:], pat_parts[1:]
    )
