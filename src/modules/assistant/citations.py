"""Citation helpers for the answer pipeline (R1.12, ARCHITECTURE §8.1).

Pure functions — no I/O, no database calls.  All logic is stateless and
easily unit-tested.
"""

from __future__ import annotations

import re

__all__ = [
    "LiveCitationFilter",
    "detect_abstain",
    "parse_citation_labels",
    "renumber_citations",
    "strip_unknown_citations",
]

# Match standalone 1–2 digit citation markers like [1] or [12], ignoring
# identifier indexing (items[0]) and markdown links ([1](https://...)).  Some
# models leave out the space ("the brand[4]."), so a marker behind a word counts
# when the sentence or line ends there.  SafeMarkdown.tsx uses the same rule.
_CITATION_RE = re.compile(
    r"(?:(?<!\w)|(?=\[\d{1,2}\](?:\[|[.;!?)](?!\w)|\s*(?:\n|$))))\[(\d{1,2})\](?!\()"
)
_CODE_SPAN_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")
# The same, plus code that is still being typed.
_OPEN_CODE_RE = re.compile(r"```[\s\S]*?(?:```|$)|`[^`\n]+(?:`|$)")
# A marker that may still change: "[", "[1" or "[1]" (a "(" could follow).
_PARTIAL_MARKER_RE = re.compile(r"\[\d{0,2}\]?$")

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
    return renumber_citations(text, {label: label for label in valid_labels})


def renumber_citations(text: str, new_labels: dict[int, int]) -> str:
    """Give every ``[n]`` marker its new number, and remove markers that have none.

    Code is left untouched, as in :func:`strip_unknown_citations`.
    """

    def _keep(match: re.Match[str]) -> str:
        label = new_labels.get(int(match.group(1)))
        return "" if label is None else f"[{label}]"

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


class LiveCitationFilter:
    """Drop ``[n]`` markers that name no source while an answer is streamed.

    Text that may still turn into a marker is held back until the next piece.
    """

    def __init__(self, valid_labels: set[int]) -> None:
        """Remember which labels have a source."""
        self._valid = valid_labels
        self._raw = ""
        self._sent = 0

    def feed(self, text: str) -> str:
        """Add *text* and return what can be shown now."""
        self._raw += text
        partial = _PARTIAL_MARKER_RE.search(self._raw)
        return self._release(partial.start() if partial else len(self._raw))

    def flush(self) -> str:
        """Return the text that is still held back."""
        return self._release(len(self._raw))

    def _release(self, end: int) -> str:
        code = [m.span() for m in _OPEN_CODE_RE.finditer(self._raw)]
        parts: list[str] = []
        for match in _CITATION_RE.finditer(self._raw, self._sent, end):
            in_code = any(start <= match.start() < stop for start, stop in code)
            if in_code or int(match.group(1)) in self._valid:
                continue
            parts.append(self._raw[self._sent : match.start()])
            self._sent = match.end()
        parts.append(self._raw[self._sent : end])
        self._sent = end
        return "".join(parts)
