"""Post-retrieval scoring, per-document capping and top-k selection (ARCHITECTURE §7.3).

All functions are pure Python — no database calls.  The weights are provisional
starting points, tuned with the evaluation harness in S-05 (R1.10).
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, fields
from datetime import date

from src.modules.ingestion.doc_types import AdrStatus, DocType
from src.modules.retrieval.hybrid import ChunkMatch

__all__ = [
    "RankingWeights",
    "ScoredChunk",
    "add_discussed",
    "add_introduction",
    "doc_cap",
    "merge_matches",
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
    return s * _recency(match.doc_date, weights)


def _scored(match: ChunkMatch, score: float) -> ScoredChunk:
    """Return *match* with its final score."""
    values = {f.name: getattr(match, f.name) for f in fields(ScoredChunk) if f.name != "score"}
    values["heading_path"] = list(match.heading_path)
    return ScoredChunk(score=score, **values)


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
        result.append(_scored(m, s))

    return result


def merge_matches(*searches: list[ChunkMatch]) -> list[ChunkMatch]:
    """Join the results of several searches; a chunk found twice keeps its best score."""
    best: dict[uuid.UUID, ChunkMatch] = {}
    for match in (m for matches in searches for m in matches):
        known = best.get(match.chunk_id)
        if known is None or match.rrf_score > known.rrf_score:
            best[match.chunk_id] = match
    return list(best.values())


def add_discussed(
    ranked: list[ScoredChunk], discussed: list[ChunkMatch], top_k: int
) -> list[ScoredChunk]:
    """Return the best of *ranked* followed by the *discussed* chunks, *top_k* in all.

    The weakest results make room, but the last chunk of a tool stays while another
    tool has several, so a comparison still sees every tool that was found.
    """
    ids = {match.chunk_id for match in discussed}
    result = [chunk for chunk in ranked if chunk.chunk_id not in ids]
    result += [_scored(m, 0.0) for m in discussed]
    while len(result) > top_k:
        per_tool = Counter(chunk.tool_id for chunk in result)
        removable = range(len(result) - len(discussed) - 1, -1, -1)
        spare = (i for i in removable if per_tool[result[i].tool_id] > 1)
        del result[next(spare, removable[0])]
    return result


def add_introduction(
    ranked: list[ScoredChunk], introduction: list[ChunkMatch]
) -> list[ScoredChunk]:
    """Return *ranked* followed by the introduction chunks that it does not have yet."""
    found = {chunk.chunk_id for chunk in ranked}
    return ranked + [_scored(m, 0.0) for m in introduction if m.chunk_id not in found]
