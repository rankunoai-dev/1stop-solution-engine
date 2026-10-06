"""Citation helpers for the answer pipeline (R1.12, ARCHITECTURE §8.1).

Pure functions — no I/O, no database calls.  All logic is stateless and
easily unit-tested.
"""

from __future__ import annotations

import re

__all__ = [
    "detect_abstain",
    "parse_citation_labels",
    "strip_unknown_citations",
]

_CITATION_RE = re.compile(r"\[(\d+)\]")

_CANNOT_ANSWER_PATTERNS = [
    "i couldn't find",
    "i could not find",
    "not in the documentation",
    "not found in the documentation",
    "no information in",
    "i don't have information",
]


def parse_citation_labels(text: str) -> list[int]:
    """Return sorted list of unique citation label ints found in *text*.

    Scans for ``[n]`` patterns where ``n`` is a decimal integer and returns
    the unique values in ascending order.

    Args:
        text: The text to scan for citation markers.

    Returns:
        Sorted list of unique integer citation labels.

    Example::

        >>> parse_citation_labels("See [1] and [3]. Also [1].")
        [1, 3]
    """
    found = {int(m.group(1)) for m in _CITATION_RE.finditer(text)}
    return sorted(found)


def strip_unknown_citations(text: str, valid_labels: set[int]) -> str:
    """Remove ``[n]`` markers where *n* is not in *valid_labels*.

    Leaves all other text unchanged.  Consecutive markers are each checked
    independently.

    Args:
        text: Text that may contain ``[n]`` citation markers.
        valid_labels: Set of label integers that are considered valid.

    Returns:
        Text with invalid citation markers removed.

    Example::

        >>> strip_unknown_citations("Hello [1][99].", {1})
        'Hello [1].'
    """

    def _keep(match: re.Match[str]) -> str:
        label = int(match.group(1))
        return match.group(0) if label in valid_labels else ""

    return _CITATION_RE.sub(_keep, text)


def detect_abstain(text: str) -> bool:
    """Return ``True`` if *text* contains a standard 'cannot answer' phrase.

    The check is case-insensitive so it catches variations in capitalisation.

    Args:
        text: The assistant's response text to inspect.

    Returns:
        ``True`` when any ``_CANNOT_ANSWER_PATTERNS`` phrase is found.

    Example::

        >>> detect_abstain("I couldn't find this in the documentation.")
        True
        >>> detect_abstain("The answer is 42.")
        False
    """
    lower = text.lower()
    return any(pattern in lower for pattern in _CANNOT_ANSWER_PATTERNS)
