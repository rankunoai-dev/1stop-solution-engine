"""Post-retrieval scoring, per-document capping and top-k selection (ARCHITECTURE §7.3).

All functions are pure Python — no database calls.  The weights are provisional
starting points, tuned with the evaluation harness in S-05 (R1.10).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from src.modules.ingestion.doc_types import AdrStatus, DocType
from src.modules.retrieval.hybrid import ChunkMatch

__all__ = [
    "RankingWeights",
    "ScoredChunk",
    "doc_cap",
    "rank_chunks",
]


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RankingWeights:
    """Multipliers and parameters for the retrieval scoring formula.

    All values are provisional (ARCHITECTURE §7.3); tune with the eval harness.
    """

    scope_boost: float = 1.5
    """Multiplier when a chunk's tool matches the caller's tool context."""

    authoritative_boost: float = 1.2
    """Multiplier for chunks marked authoritative."""

    status_note_penalty: float = 0.6
    """Multiplier for status-note documents."""

    superseded_penalty: float = 0.5
    """Multiplier for superseded ADRs."""

    recency_min: float = 0.8
    """Minimum recency multiplier applied to documents older than ``recency_months``."""

    recency_months: int = 12
    """Age in months at which the recency multiplier reaches ``recency_min``."""

    feedback_weight: float = 0.1
    """Weight applied to ``chunk.feedback_score`` (clamped multiplier in [0.5, 1.5])."""


@dataclass
class ScoredChunk:
    """A chunk after post-retrieval scoring and selection."""

    chunk_id: uuid.UUID
    score: float
    tool_id: uuid.UUID
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    ordinal: int
    heading_path: list[str]
    text: str
    token_count: int
    doc_type: str
    doc_date: date | None
    authoritative: bool
    restricted: bool
    path: str
    title: str | None
    adr_status: str | None
    url: str | None = None


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def _recency(doc_date: date | None, weights: RankingWeights) -> float:
    """Return a recency multiplier in [``recency_min``, 1.0].

    Scales linearly from 1.0 (today) to ``recency_min`` (``recency_months`` ago
    or older).  Undated documents receive 1.0.
    """
    if doc_date is None:
        return 1.0
    today = date.today()
    age_days = max(0, (today - doc_date).days)
    age_months = age_days / 30.44
    if age_months >= weights.recency_months:
        return weights.recency_min
    t = age_months / weights.recency_months
    return 1.0 - t * (1.0 - weights.recency_min)


def _score(
    match: ChunkMatch,
    weights: RankingWeights,
    scope_tool_id: uuid.UUID | None,
) -> float:
    """Compute the weighted retrieval score for one match (ARCHITECTURE §7.3).

    Applies multipliers in order: scope → authoritative → status_note →
    superseded → recency.
    """
    s = match.rrf_score
    if scope_tool_id is not None and match.tool_id == scope_tool_id:
        s *= weights.scope_boost
    if match.authoritative:
        s *= weights.authoritative_boost
    if match.doc_type == DocType.STATUS_NOTE:
        s *= weights.status_note_penalty
    if match.adr_status == AdrStatus.SUPERSEDED:
        s *= weights.superseded_penalty
    s *= _recency(match.doc_date, weights)
    fb_mult = max(0.5, min(1.5, 1.0 + match.feedback_score * weights.feedback_weight))
    s *= fb_mult
    return s


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def doc_cap(matches: list[ChunkMatch], scope_tool_id: uuid.UUID | None, top_k: int) -> int:
    """Return how many chunks one document may give.

    Normally two, for variety. A chosen tool may have only a README, which can
    then fill the whole result.
    """
    if scope_tool_id is None or not matches:
        return 2
    return max(2, top_k // len({m.document_id for m in matches}))


def rank_chunks(
    matches: list[ChunkMatch],
    weights: RankingWeights,
    *,
    scope_tool_id: uuid.UUID | None = None,
    top_k: int = 8,
    per_doc_cap: int = 2,
) -> list[ScoredChunk]:
    """Score, cap per-document, and return the top-k chunks.

    Args:
        matches:       Raw matches from :func:`~.hybrid.hybrid_search`.
        weights:       Scoring multipliers.
        scope_tool_id: When set, chunks from this tool receive ``scope_boost``.
        top_k:         Maximum chunks to return.
        per_doc_cap:   Maximum chunks from any single document in the result.

    Returns:
        At most ``top_k`` :class:`ScoredChunk` objects, descending by score,
        with at most ``per_doc_cap`` from any one document.
    """
    if not matches:
        return []

    scored: list[tuple[float, ChunkMatch]] = [
        (_score(m, weights, scope_tool_id), m) for m in matches
    ]
    scored.sort(key=lambda t: t[0], reverse=True)

    doc_counts: dict[uuid.UUID, int] = defaultdict(int)
    result: list[ScoredChunk] = []

    for s, m in scored:
        if len(result) >= top_k:
            break
        if doc_counts[m.document_id] >= per_doc_cap:
            continue
        doc_counts[m.document_id] += 1
        result.append(
            ScoredChunk(
                chunk_id=m.chunk_id,
                score=s,
                tool_id=m.tool_id,
                document_id=m.document_id,
                document_version_id=m.document_version_id,
                ordinal=m.ordinal,
                heading_path=list(m.heading_path),
                text=m.text,
                token_count=m.token_count,
                doc_type=m.doc_type,
                doc_date=m.doc_date,
                authoritative=m.authoritative,
                restricted=m.restricted,
                path=m.path,
                title=m.title,
                url=m.url,
                adr_status=m.adr_status,
            )
        )

    return result
