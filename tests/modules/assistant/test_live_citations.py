"""Unit tests for LiveCitationFilter."""

from __future__ import annotations

import pytest

from src.modules.assistant.citations import LiveCitationFilter


@pytest.mark.parametrize("size", [1, 2, 3, 100])
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Use Docker [1][9]. Done [2].", "Use Docker [1]. Done [2]."),
        ("The last one is unknown [9]", "The last one is unknown "),
        ("Code `a [9]` and ```\nx [9]\n``` stay", "Code `a [9]` and ```\nx [9]\n``` stay"),
        ("items[9], [2026] and [9](http://x) stay", "items[9], [2026] and [9](http://x) stay"),
        ("An open bracket [", "An open bracket ["),
    ],
)
def test_unknown_labels_never_show(text: str, expected: str, size: int) -> None:
    live = LiveCitationFilter({1, 2})
    shown = [live.feed(text[i : i + size]) for i in range(0, len(text), size)]
    assert "".join(shown) + live.flush() == expected
    assert not any("[9]" in s for s in shown if "[9]" not in expected)
