"""Unit tests for src.modules.assistant.citations (R1.12)."""

from __future__ import annotations

from src.modules.assistant.citations import (
    detect_abstain,
    parse_citation_labels,
    strip_unknown_citations,
)

# ---------------------------------------------------------------------------
# parse_citation_labels
# ---------------------------------------------------------------------------


class TestParseCitationLabels:
    def test_single_label(self) -> None:
        assert parse_citation_labels("See [1].") == [1]

    def test_multiple_distinct_labels(self) -> None:
        assert parse_citation_labels("From [3] and [1] and [2].") == [1, 2, 3]

    def test_deduplicates_repeated_labels(self) -> None:
        assert parse_citation_labels("[1] see also [1].") == [1]

    def test_empty_string_returns_empty_list(self) -> None:
        assert parse_citation_labels("") == []

    def test_no_labels_returns_empty_list(self) -> None:
        assert parse_citation_labels("No markers here.") == []

    def test_labels_in_sorted_order(self) -> None:
        result = parse_citation_labels("[5][3][1][4][2]")
        assert result == [1, 2, 3, 4, 5]

    def test_large_label_number(self) -> None:
        assert parse_citation_labels("[99]") == [99]

    def test_zero_label(self) -> None:
        # [0] is a valid pattern even if not used by the pipeline
        assert parse_citation_labels("[0]") == [0]

    def test_adjacent_labels(self) -> None:
        assert parse_citation_labels("[1][2][3]") == [1, 2, 3]

    def test_labels_with_surrounding_text(self) -> None:
        text = "Step one [1], step two [2], and note [3]."
        assert parse_citation_labels(text) == [1, 2, 3]

    def test_ignores_code_years_subscripts_and_links(self) -> None:
        text = (
            "In Python `items[0]` and arr[1] during [2026], "
            "see [1](https://example.com) and ```\nx = data[2]\n``` plus real [3]."
        )
        assert parse_citation_labels(text) == [3]


# ---------------------------------------------------------------------------
# strip_unknown_citations
# ---------------------------------------------------------------------------


class TestStripUnknownCitations:
    def test_removes_unknown_label(self) -> None:
        result = strip_unknown_citations("Hello [99].", {1, 2})
        assert result == "Hello ."

    def test_keeps_valid_label(self) -> None:
        result = strip_unknown_citations("Hello [1].", {1, 2})
        assert result == "Hello [1]."

    def test_mixed_valid_and_invalid(self) -> None:
        result = strip_unknown_citations("See [1] and [5].", {1})
        assert result == "See [1] and ."

    def test_empty_valid_set_removes_all(self) -> None:
        result = strip_unknown_citations("[1][2][3]", set())
        assert result == ""

    def test_no_markers_unchanged(self) -> None:
        text = "No citations here."
        assert strip_unknown_citations(text, {1, 2}) == text

    def test_all_valid_unchanged(self) -> None:
        text = "[1] first, [2] second."
        assert strip_unknown_citations(text, {1, 2}) == text

    def test_adjacent_mixed_markers(self) -> None:
        result = strip_unknown_citations("[1][2]", {1})
        assert result == "[1]"

    def test_empty_text_returns_empty(self) -> None:
        assert strip_unknown_citations("", {1, 2}) == ""

    def test_large_valid_label(self) -> None:
        assert strip_unknown_citations("[8]", {8}) == "[8]"

    def test_large_invalid_label(self) -> None:
        assert strip_unknown_citations("[8]", {1}) == ""

    def test_preserves_code_spans_and_links(self) -> None:
        text = "Use `arr[1]` and [1](https://example.com) plus [99] and [1]."
        assert strip_unknown_citations(text, {1}) == (
            "Use `arr[1]` and [1](https://example.com) plus  and [1]."
        )


# ---------------------------------------------------------------------------
# detect_abstain
# ---------------------------------------------------------------------------


class TestDetectAbstain:
    def test_canonical_phrase(self) -> None:
        assert detect_abstain("I couldn't find this in the documentation.") is True

    def test_could_not_variant(self) -> None:
        assert detect_abstain("I could not find any matching results.") is True

    def test_not_in_documentation(self) -> None:
        assert detect_abstain("This topic is not in the documentation.") is True

    def test_not_found_in_documentation(self) -> None:
        assert detect_abstain("The answer was not found in the documentation.") is True

    def test_no_information_in(self) -> None:
        assert detect_abstain("There is no information in the provided docs.") is True

    def test_dont_have_information(self) -> None:
        assert detect_abstain("I don't have information on this topic.") is True

    def test_positive_answer_returns_false(self) -> None:
        assert detect_abstain("The tool can be found at /dashboard. [1]") is False

    def test_empty_string_returns_false(self) -> None:
        assert detect_abstain("") is False

    def test_case_insensitive_uppercase(self) -> None:
        assert detect_abstain("I COULDN'T FIND THIS IN THE DOCUMENTATION.") is True

    def test_case_insensitive_mixed(self) -> None:
        assert detect_abstain("I Couldn't Find This.") is True

    def test_partial_match_inside_longer_sentence(self) -> None:
        # Phrase embedded in a longer answer
        assert detect_abstain("Sorry, I couldn't find any details in our docs.") is True

    def test_normal_answer_with_citation(self) -> None:
        assert detect_abstain("Use the --help flag [1] to see options.") is False

    def test_ignores_typo_false_positive(self) -> None:
        assert (
            detect_abstain("I couldn't find a typo in your config; run `onestop serve` [1].")
            is False
        )

    def test_catches_paraphrased_abstentions(self) -> None:
        assert detect_abstain("Sorry, the provided docs do not mention SSO.") is True
        assert detect_abstain("That setting is not covered in the docs.") is True


def test_marker_without_a_space_counts_at_the_end_of_a_claim() -> None:
    text = (
        "Tracks brands[4].\n- Lists pages[2][3]\n- Uses arr[1] and items[5].name and items[6], too"
    )
    assert parse_citation_labels(text) == [2, 3, 4]
    assert strip_unknown_citations("Tracks brands[9]. See arr[8] here", {1}) == (
        "Tracks brands. See arr[8] here"
    )
