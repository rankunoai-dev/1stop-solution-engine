"""Match score rules that need no database."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from src.modules.retrieval.confidence import (
    MatchState,
    MatchThresholds,
    RequirementScore,
    ToolMatch,
    score_to_state,
    split_requirements,
)


@pytest.mark.parametrize(
    ("score", "state"),
    [
        (1.0, MatchState.FULL),
        (0.801, MatchState.FULL),
        (0.80, MatchState.PARTIAL),
        (0.40, MatchState.PARTIAL),
        (0.399, MatchState.NONE),
        (0.0, MatchState.NONE),
    ],
)
def test_default_borders(score: float, state: MatchState) -> None:
    assert score_to_state(score, MatchThresholds()) is state


def test_borders_can_be_changed() -> None:
    assert score_to_state(0.7, MatchThresholds(full=0.6, partial=0.2)) is MatchState.FULL


def test_borders_in_the_wrong_order_are_refused() -> None:
    with pytest.raises(ValidationError):
        MatchThresholds(full=0.3, partial=0.5)


def test_every_sentence_is_one_requirement() -> None:
    assert split_requirements("Remove duplicate rows. Sort the rows by date!\nSave as CSV") == [
        "Remove duplicate rows",
        "Sort the rows by date",
        "Save as CSV",
    ]


def test_joined_actions_are_split_but_word_pairs_are_not() -> None:
    assert split_requirements("Write titles and descriptions, and then email them to clients") == [
        "Write titles and descriptions",
        "email them to clients",
    ]


def test_file_names_and_numbers_stay_whole() -> None:
    assert split_requirements("Read data.csv and keep version 2.5 of it") == [
        "Read data.csv and keep version 2.5 of it"
    ]


def test_small_talk_is_not_a_requirement() -> None:
    assert split_requirements("Hello! I need help. Remove duplicate rows. Thanks") == [
        "Remove duplicate rows"
    ]
    assert split_requirements("Can you please help me?") == []


def _match(scores: list[float], missing: list[str]) -> ToolMatch:
    return ToolMatch(
        tool_id=uuid.uuid4(),
        requirements=[RequirementScore(text="x", score=s) for s in scores],
        missing_words=missing,
    )


def test_tool_score_is_the_average_over_the_requirements() -> None:
    assert _match([1.0, 0.5], []).score(MatchThresholds()) == 0.75


def test_an_unknown_key_word_never_gives_a_full_match() -> None:
    match = _match([1.0, 1.0], ["german"])
    assert score_to_state(match.score(MatchThresholds()), MatchThresholds()) is MatchState.PARTIAL
    assert _match([0.1], ["german"]).score(MatchThresholds()) == 0.1
