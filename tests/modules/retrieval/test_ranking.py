"""Unit tests for src.modules.retrieval.ranking.

All tests are pure Python — no database required.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from src.modules.retrieval.hybrid import ChunkMatch
from src.modules.retrieval.ranking import (
    RankingWeights,
    ScoredChunk,
    _recency,
    _score,
    add_discussed,
    doc_cap,
    merge_matches,
    rank_chunks,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_SPACE = uuid.uuid4()
_TOOL_A = uuid.uuid4()
_TOOL_B = uuid.uuid4()
_DOC_A = uuid.uuid4()
_DOC_B = uuid.uuid4()
_VER_A = uuid.uuid4()


def _match(
    *,
    chunk_id: uuid.UUID | None = None,
    rrf_score: float = 0.1,
    tool_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
    doc_type: str = "guide",
    doc_date: date | None = None,
    authoritative: bool = False,
    restricted: bool = False,
    adr_status: str | None = None,
    path: str = "docs/guide.md",
    title: str | None = "Guide",
) -> ChunkMatch:
    return ChunkMatch(
        chunk_id=chunk_id or uuid.uuid4(),
        rrf_score=rrf_score,
        tool_id=tool_id or _TOOL_A,
        document_version_id=_VER_A,
        document_id=document_id or _DOC_A,
        ordinal=0,
        heading_path=[],
        text="Some text.",
        token_count=5,
        doc_type=doc_type,
        doc_date=doc_date,
        authoritative=authoritative,
        restricted=restricted,
        path=path,
        title=title,
        adr_status=adr_status,
    )


# ---------------------------------------------------------------------------
# RankingWeights
# ---------------------------------------------------------------------------


class TestRankingWeights:
    def test_defaults(self) -> None:
        w = RankingWeights()
        assert w.scope_boost == 1.5
        assert w.authoritative_boost == 1.2
        assert w.status_note_penalty == 0.6
        assert w.superseded_penalty == 0.5
        assert w.recency_min == 0.8
        assert w.recency_months == 12

    def test_frozen(self) -> None:
        w = RankingWeights()
        with pytest.raises(AttributeError):
            w.scope_boost = 2.0  # type: ignore[misc]

    def test_custom_values(self) -> None:
        w = RankingWeights(scope_boost=2.0, recency_months=6)
        assert w.scope_boost == 2.0
        assert w.recency_months == 6


# ---------------------------------------------------------------------------
# _recency
# ---------------------------------------------------------------------------


class TestRecency:
    def test_no_date_returns_one(self) -> None:
        assert _recency(None, RankingWeights()) == 1.0

    def test_today_returns_one(self) -> None:
        assert _recency(date.today(), RankingWeights()) == pytest.approx(1.0, abs=1e-9)

    def test_older_than_recency_months_returns_min(self) -> None:
        w = RankingWeights(recency_min=0.8, recency_months=12)
        old_date = date.today() - timedelta(days=400)  # > 12 months
        assert _recency(old_date, w) == pytest.approx(0.8)

    def test_exactly_at_recency_months_returns_min(self) -> None:
        w = RankingWeights(recency_min=0.7, recency_months=6)
        boundary = date.today() - timedelta(days=round(6 * 30.44))
        assert _recency(boundary, w) == pytest.approx(0.7, abs=0.02)

    def test_midpoint_interpolates(self) -> None:
        w = RankingWeights(recency_min=0.8, recency_months=12)
        # ~6 months old → roughly midpoint → score ≈ 0.9
        mid_date = date.today() - timedelta(days=round(6 * 30.44))
        result = _recency(mid_date, w)
        assert 0.8 < result < 1.0

    def test_future_date_returns_one(self) -> None:
        future = date.today() + timedelta(days=30)
        assert _recency(future, RankingWeights()) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# _score
# ---------------------------------------------------------------------------


class TestScore:
    def test_no_multipliers_equals_rrf(self) -> None:
        w = RankingWeights()
        m = _match(rrf_score=0.05, doc_date=date.today())
        s = _score(m, w, scope_tool_id=None)
        assert s == pytest.approx(0.05)

    def test_scope_boost_applied_when_tool_matches(self) -> None:
        w = RankingWeights(scope_boost=1.5)
        m = _match(rrf_score=0.1, tool_id=_TOOL_A, doc_date=date.today())
        s = _score(m, w, scope_tool_id=_TOOL_A)
        assert s == pytest.approx(0.1 * 1.5)

    def test_scope_boost_not_applied_when_tool_differs(self) -> None:
        w = RankingWeights(scope_boost=1.5)
        m = _match(rrf_score=0.1, tool_id=_TOOL_B, doc_date=date.today())
        s = _score(m, w, scope_tool_id=_TOOL_A)
        assert s == pytest.approx(0.1)

    def test_scope_boost_not_applied_when_no_scope(self) -> None:
        w = RankingWeights(scope_boost=1.5)
        m = _match(rrf_score=0.1, doc_date=date.today())
        assert _score(m, w, scope_tool_id=None) == pytest.approx(0.1)

    def test_authoritative_boost(self) -> None:
        w = RankingWeights(authoritative_boost=1.2)
        m = _match(rrf_score=0.1, authoritative=True, doc_date=date.today())
        s = _score(m, w, scope_tool_id=None)
        assert s == pytest.approx(0.1 * 1.2)

    def test_status_note_penalty(self) -> None:
        w = RankingWeights(status_note_penalty=0.6)
        m = _match(rrf_score=0.1, doc_type="status_note", doc_date=date.today())
        s = _score(m, w, scope_tool_id=None)
        assert s == pytest.approx(0.1 * 0.6)

    def test_superseded_penalty(self) -> None:
        w = RankingWeights(superseded_penalty=0.5)
        m = _match(rrf_score=0.1, doc_type="adr", adr_status="superseded", doc_date=date.today())
        s = _score(m, w, scope_tool_id=None)
        assert s == pytest.approx(0.1 * 0.5)

    def test_accepted_adr_no_penalty(self) -> None:
        w = RankingWeights(superseded_penalty=0.5)
        m = _match(rrf_score=0.1, doc_type="adr", adr_status="accepted", doc_date=date.today())
        s = _score(m, w, scope_tool_id=None)
        assert s == pytest.approx(0.1)

    def test_multipliers_combine(self) -> None:
        w = RankingWeights(
            scope_boost=1.5,
            authoritative_boost=1.2,
            status_note_penalty=1.0,
            superseded_penalty=1.0,
            recency_min=1.0,
        )
        m = _match(rrf_score=0.1, tool_id=_TOOL_A, authoritative=True, doc_date=date.today())
        s = _score(m, w, scope_tool_id=_TOOL_A)
        assert s == pytest.approx(0.1 * 1.5 * 1.2)


# ---------------------------------------------------------------------------
# rank_chunks
# ---------------------------------------------------------------------------


class TestRankChunks:
    def test_empty_input(self) -> None:
        assert rank_chunks([], RankingWeights()) == []

    def test_single_match(self) -> None:
        m = _match(rrf_score=0.1, doc_date=date.today())
        result = rank_chunks([m], RankingWeights())
        assert len(result) == 1
        assert isinstance(result[0], ScoredChunk)
        assert result[0].chunk_id == m.chunk_id

    def test_sorted_by_score_descending(self) -> None:
        w = RankingWeights(recency_min=1.0)  # neutralize recency for clean comparison
        low = _match(rrf_score=0.01, doc_date=None)
        high = _match(rrf_score=0.1, doc_date=None)
        medium = _match(rrf_score=0.05, doc_date=None)
        result = rank_chunks([low, high, medium], w)
        scores = [c.score for c in result]
        assert scores == sorted(scores, reverse=True)

    def test_top_k_limit(self) -> None:
        w = RankingWeights(recency_min=1.0)
        matches = [
            _match(rrf_score=0.1, doc_date=None, document_id=uuid.uuid4()) for _ in range(20)
        ]
        result = rank_chunks(matches, w, top_k=5)
        assert len(result) == 5

    def test_per_doc_cap(self) -> None:
        w = RankingWeights(recency_min=1.0)
        doc_id = uuid.uuid4()
        # 5 chunks from the same document
        matches = [_match(rrf_score=0.1, doc_date=None, document_id=doc_id) for _ in range(5)]
        result = rank_chunks(matches, w, per_doc_cap=2, top_k=10)
        assert len(result) == 2

    def test_per_doc_cap_across_multiple_docs(self) -> None:
        w = RankingWeights(recency_min=1.0)
        doc_a = uuid.uuid4()
        doc_b = uuid.uuid4()
        matches = [
            _match(rrf_score=0.1, doc_date=None, document_id=doc_a),
            _match(rrf_score=0.09, doc_date=None, document_id=doc_a),
            _match(rrf_score=0.08, doc_date=None, document_id=doc_a),  # cap hit
            _match(rrf_score=0.07, doc_date=None, document_id=doc_b),
            _match(rrf_score=0.06, doc_date=None, document_id=doc_b),
            _match(rrf_score=0.05, doc_date=None, document_id=doc_b),  # cap hit
        ]
        result = rank_chunks(matches, w, per_doc_cap=2, top_k=10)
        assert len(result) == 4
        doc_ids = [c.document_id for c in result]
        assert doc_ids.count(doc_a) == 2
        assert doc_ids.count(doc_b) == 2

    def test_scope_tool_id_boosts_score(self) -> None:
        w = RankingWeights(scope_boost=1.5, recency_min=1.0)
        scoped = _match(rrf_score=0.05, tool_id=_TOOL_A, doc_date=None, document_id=uuid.uuid4())
        unscoped = _match(rrf_score=0.06, tool_id=_TOOL_B, doc_date=None, document_id=uuid.uuid4())
        result = rank_chunks([unscoped, scoped], w, scope_tool_id=_TOOL_A, top_k=2)
        # scoped: 0.05 * 1.5 = 0.075; unscoped: 0.06 — scoped should rank first
        assert result[0].chunk_id == scoped.chunk_id

    def test_restricted_chunk_passthrough(self) -> None:
        """rank_chunks does NOT filter restricted chunks — that is the SQL's job."""
        w = RankingWeights(recency_min=1.0)
        restricted = _match(rrf_score=0.1, restricted=True, doc_date=None)
        result = rank_chunks([restricted], w)
        assert len(result) == 1
        assert result[0].restricted is True

    def test_scored_chunk_fields_match_input(self) -> None:
        w = RankingWeights(recency_min=1.0)
        cid = uuid.uuid4()
        m = _match(
            chunk_id=cid,
            rrf_score=0.05,
            doc_date=None,
            doc_type="guide",
            authoritative=True,
            path="docs/guide.md",
            title="Guide",
        )
        result = rank_chunks([m], w)
        sc = result[0]
        assert sc.chunk_id == cid
        assert sc.doc_type == "guide"
        assert sc.authoritative is True
        assert sc.path == "docs/guide.md"
        assert sc.title == "Guide"

    def test_heading_path_is_copy(self) -> None:
        """ScoredChunk.heading_path must be a new list, not the same object."""
        w = RankingWeights(recency_min=1.0)
        original_hp = ["Root", "Section"]
        m = _match(doc_date=None)
        m.heading_path = original_hp
        result = rank_chunks([m], w)
        result[0].heading_path.append("Extra")
        assert original_hp == ["Root", "Section"]


def test_a_chosen_tool_with_one_document_can_fill_the_result() -> None:
    one = [_match(document_id=uuid.UUID(int=1)) for _ in range(8)]
    many = [_match(document_id=uuid.UUID(int=i)) for i in range(8)]
    assert doc_cap(one, None, 8) == 2
    assert doc_cap(one, _TOOL_A, 8) == 8
    assert doc_cap(many, _TOOL_A, 8) == 2
    assert doc_cap([], _TOOL_A, 8) == 2


def test_merged_searches_keep_the_best_score() -> None:
    chunk = uuid.uuid4()
    low, high = _match(chunk_id=chunk, rrf_score=0.01), _match(chunk_id=chunk, rrf_score=0.03)
    other = _match(rrf_score=0.02)
    assert merge_matches([low, other], [high]) == [high, other]


def test_discussed_chunks_replace_the_weakest_results_without_repeats() -> None:
    found = [_match(rrf_score=0.09 - i / 100, document_id=uuid.uuid4()) for i in range(4)]
    ranked = rank_chunks(found, RankingWeights(), top_k=4)
    new = _match()
    result = [c.chunk_id for c in add_discussed(ranked, [found[0], new], 4)]
    assert result == [found[1].chunk_id, found[2].chunk_id, found[0].chunk_id, new.chunk_id]


def test_discussed_chunks_do_not_push_out_the_only_chunk_of_another_tool() -> None:
    tool_b = uuid.uuid4()
    found = [_match(rrf_score=0.09 - i / 100, document_id=uuid.uuid4()) for i in range(3)]
    only = _match(rrf_score=0.01, document_id=uuid.uuid4(), tool_id=tool_b)
    ranked = rank_chunks([*found, only], RankingWeights(), top_k=4)
    new = _match()
    result = [c.chunk_id for c in add_discussed(ranked, [new], 4)]
    assert result == [found[0].chunk_id, found[1].chunk_id, only.chunk_id, new.chunk_id]
