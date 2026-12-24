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

# Match standalone 1–2 digit citation markers like [1] or [12], ignoring
# identifier indexing (items[0]) and markdown links ([1](https://...)).
_CITATION_RE = re.compile(r"(?<!\w)\[(\d{1,2})\](?!\()")
_CODE_SPAN_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")

_CANNOT_ANSWER_PATTERNS = [
    "i couldn't find",
    "i could not find",
    "not in the documentation",
    "not found in the documentation",
    "no information in",
    "i don't have information",
    "do not mention",
    "does not mention",
    "not mentioned in the",
    "not covered in",
    "cannot answer this from",
    "cannot determine from",
    "no relevant documentation",
]

# Phrases that look like abstention substrings but appear in normal cited answers.
_NON_ABSTAIN_FALSE_POSITIVES = (
    "couldn't find a typo",
    "could not find a typo",
    "couldn't find any typo",
    "couldn't find any error",
    "couldn't find any bug",
)


def parse_citation_labels(text: str) -> list[int]:
    """Return sorted list of unique citation label ints found in *text*.

    Ignores fenced/inline code spans, identifier subscripts (``items[0]``),
    years (``[2026]``), and markdown links (``[1](https://...)``).

    Args:
        text: The text to scan for citation markers.

    Returns:
        Sorted list of unique integer citation labels.

    Example::

        >>> parse_citation_labels("See [1] and [3]. Also [1].")
        [1, 3]
    """
    scrubbed = _CODE_SPAN_RE.sub("", text)
    found = {int(m.group(1)) for m in _CITATION_RE.finditer(scrubbed)}
    return sorted(found)


def strip_unknown_citations(text: str, valid_labels: set[int]) -> str:
    """Remove ``[n]`` markers where *n* is not in *valid_labels*.

    Code spans and fenced code blocks are left untouched so examples like
    ``arr[1]`` or ``[99]`` inside code are never altered.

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

    parts: list[str] = []
    pos = 0
    for code_match in _CODE_SPAN_RE.finditer(text):
        parts.append(_CITATION_RE.sub(_keep, text[pos : code_match.start()]))
        parts.append(code_match.group(0))
        pos = code_match.end()
    parts.append(_CITATION_RE.sub(_keep, text[pos:]))
    return "".join(parts)


def detect_abstain(text: str) -> bool:
    """Return ``True`` if *text* contains a standard 'cannot answer' phrase.

    Case-insensitive and filters known false positives (e.g. "couldn't find a
    typo" in a cited answer).

    Args:
        text: The assistant's response text to inspect.

    Returns:
        ``True`` when an abstention phrase is detected.

    Example::

        >>> detect_abstain("I couldn't find this in the documentation.")
        True
        >>> detect_abstain("The answer is 42.")
        False
    """
    lower = text.lower()
    for phrase in _NON_ABSTAIN_FALSE_POSITIVES:
        lower = lower.replace(phrase, "")
    return any(pattern in lower for pattern in _CANNOT_ANSWER_PATTERNS)
