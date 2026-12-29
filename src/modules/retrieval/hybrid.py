"""Hybrid search engine: vector + FTS + trigram via Reciprocal Rank Fusion (ARCHITECTURE §7.2).

Three parallel CTEs are fused with RRF, then joined to chunk and document rows
to return all data needed for downstream ranking.  Every CTE contains the full
access filter so no restricted or out-of-scope chunk can appear in any branch.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.ingestion.onestop_yaml import INDEX_DOCUMENT_RE

__all__ = [
    "ChunkMatch",
    "RetrievalParams",
    "discussed_chunks",
    "hybrid_search",
    "introduction_chunks",
]


# ---------------------------------------------------------------------------
# Input / output dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievalParams:
    """All inputs for one hybrid search call."""

    space_id: uuid.UUID
    """Space that scopes the search — every CTE filters on this."""

    query: str
    """Raw question text used for FTS (kw branch) and trigram (name branch)."""

    query_vector: list[float]
    """Pre-computed embedding of the question; used for the vector branch."""

    tool_id: uuid.UUID | None = None
    """When set, restricts results to this tool (or catalog if ``include_catalog``)."""

    include_catalog: bool = True
    """Include documents from tools other than ``tool_id`` when scoped."""

    can_see_restricted: bool = False
    """True for admins; False for staff (restricted chunks are excluded)."""

    min_cosine_similarity: float = 0.0
    """Minimum cosine similarity required for vector hits (default 0.0 preserves eval)."""


@dataclass
class ChunkMatch:
    """One chunk returned by the hybrid search, with all fields needed for ranking."""

    chunk_id: uuid.UUID
    rrf_score: float
    # chunk-level fields (denormalised during ingestion)
    tool_id: uuid.UUID
    document_version_id: uuid.UUID
    ordinal: int
    heading_path: list[str]
    text: str
    token_count: int
    doc_type: str
    doc_date: date | None
    authoritative: bool
    restricted: bool
    # document-level fields (from a JOIN via document_versions)
    document_id: uuid.UUID
    path: str
    title: str | None
    adr_status: str | None
    url: str | None = None


# ---------------------------------------------------------------------------
# Hybrid SQL
# ---------------------------------------------------------------------------

# The access filter (space_id + restricted + tool_id) is repeated in all three
# CTEs (vec, kw, name) so no single branch can leak out-of-scope chunks.
# ARCHITECTURE R-03 requires a test that asserts this for each CTE.
# Use CAST(:x AS t), never ``:x::t``: SQLAlchemy does not bind a parameter that is
# directly followed by ``::`` and Postgres then sees a literal ":x".
_HYBRID_SQL = """\
WITH params AS (
  SELECT
    CAST(:space_id AS uuid)                        AS space_id,
    CAST(:qvec AS vector)                          AS qvec,
    websearch_to_tsquery('english', :q)    AS tsq,
    CAST(:q AS text)                               AS qtext
),
vec AS (
  SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> p.qvec) AS r
  FROM onestop.chunks c
  JOIN onestop.document_versions dv ON dv.id = c.document_version_id
  JOIN onestop.documents d ON d.id = dv.document_id,
  params p
  WHERE c.space_id = p.space_id
    AND c.is_active
    AND NOT d.is_deleted
    AND (NOT c.restricted OR :can_see_restricted)
    AND (CAST(:tool_id AS uuid) IS NULL OR c.tool_id = CAST(:tool_id AS uuid) OR :include_catalog)
    AND (c.embedding <=> p.qvec) <= (1.0 - :min_cosine_sim)
  ORDER BY c.embedding <=> p.qvec
  LIMIT 40
),
kw AS (
  SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.fts, p.tsq) DESC) AS r
  FROM onestop.chunks c
  JOIN onestop.document_versions dv ON dv.id = c.document_version_id
  JOIN onestop.documents d ON d.id = dv.document_id,
  params p
  WHERE c.space_id = p.space_id
    AND c.is_active
    AND NOT d.is_deleted
    AND (NOT c.restricted OR :can_see_restricted)
    AND (CAST(:tool_id AS uuid) IS NULL OR c.tool_id = CAST(:tool_id AS uuid) OR :include_catalog)
    AND c.fts @@ p.tsq
  ORDER BY ts_rank_cd(c.fts, p.tsq) DESC
  LIMIT 40
),
name AS (
  SELECT c.id, row_number() OVER (
    ORDER BY similarity(t.name, p.qtext) DESC, c.ordinal, c.id
  ) AS r
  FROM onestop.chunks c
  JOIN onestop.document_versions dv ON dv.id = c.document_version_id
  JOIN onestop.documents d ON d.id = dv.document_id
  JOIN onestop.tools t ON t.id = c.tool_id,
  params p
  WHERE c.space_id = p.space_id
    AND c.is_active
    AND NOT d.is_deleted
    AND (NOT c.restricted OR :can_see_restricted)
    AND (CAST(:tool_id AS uuid) IS NULL OR c.tool_id = CAST(:tool_id AS uuid) OR :include_catalog)
    AND (t.name % p.qtext OR to_tsvector('english', t.name) @@ p.tsq)
  ORDER BY r
  LIMIT 20
),
rrf AS (
  SELECT id, SUM(1.0 / (60 + r)) AS rrf_score
  FROM (SELECT * FROM vec UNION ALL SELECT * FROM kw UNION ALL SELECT * FROM name) u
  GROUP BY id
  ORDER BY rrf_score DESC
  LIMIT 40
)
SELECT
  rrf.id                  AS chunk_id,
  rrf.rrf_score,
  c.tool_id,
  c.document_version_id,
  c.ordinal,
  c.heading_path,
  c.text,
  c.token_count,
  c.doc_type,
  c.doc_date,
  c.authoritative,
  c.restricted,
  dv.document_id,
  d.path,
  d.title,
  d.adr_status,
  d.url
FROM rrf
JOIN onestop.chunks            c  ON c.id  = rrf.id
JOIN onestop.document_versions dv ON dv.id = c.document_version_id
JOIN onestop.documents         d  ON d.id  = dv.document_id
ORDER BY rrf.rrf_score DESC
"""


# The first chunks of 1stop.md, or of the README when the tool has no 1stop.md.
# Ordered by chunk first, so two repositories of one tool both get a turn.
_INTRODUCTION_SQL = """\
WITH intro AS (
  SELECT d.*, lower(d.path) ~ :index_re AS is_index
  FROM onestop.documents d
  WHERE d.tool_id = CAST(:tool_id AS uuid)
    AND NOT d.is_deleted
    AND (lower(d.path) ~ :index_re OR lower(d.path) ~ '^readme(\\.[a-z]+)?$')
    AND (NOT d.restricted OR :can_see_restricted)
)
SELECT
  c.id AS chunk_id, 0.0 AS rrf_score, c.tool_id, c.document_version_id, c.ordinal,
  c.heading_path, c.text, c.token_count, c.doc_type, c.doc_date, c.authoritative,
  c.restricted, i.id AS document_id, i.path, i.title, i.adr_status, i.url
FROM intro i
JOIN onestop.chunks c ON c.document_version_id = i.current_version_id
WHERE c.is_active
  AND (NOT c.restricted OR :can_see_restricted)
  AND (i.is_index OR NOT EXISTS (SELECT 1 FROM intro WHERE is_index))
ORDER BY c.ordinal, i.path, c.id
LIMIT :limit
"""


# The chunks that the last two answers of a conversation cited, newest answer first.
_DISCUSSED_SQL = """\
WITH answers AS (
  SELECT id, created_at
  FROM onestop.messages
  WHERE conversation_id = CAST(:conversation_id AS uuid) AND role = 'assistant'
  ORDER BY created_at DESC
  LIMIT 2
),
cited AS (
  SELECT ci.chunk_id, max(a.created_at) AS at, min(ci.citation_index) AS label
  FROM answers a
  JOIN onestop.citations ci ON ci.message_id = a.id
  GROUP BY ci.chunk_id
)
SELECT
  c.id AS chunk_id, 0.0 AS rrf_score, c.tool_id, c.document_version_id, c.ordinal,
  c.heading_path, c.text, c.token_count, c.doc_type, c.doc_date, c.authoritative,
  c.restricted, d.id AS document_id, d.path, d.title, d.adr_status, d.url
FROM cited
JOIN onestop.chunks c ON c.id = cited.chunk_id
JOIN onestop.document_versions dv ON dv.id = c.document_version_id
JOIN onestop.documents d ON d.id = dv.document_id
WHERE c.is_active
  AND NOT d.is_deleted
  AND (NOT c.restricted OR :can_see_restricted)
  AND (CAST(:tool_id AS uuid) IS NULL OR c.tool_id = CAST(:tool_id AS uuid))
ORDER BY
  row_number() OVER (PARTITION BY c.tool_id ORDER BY cited.at DESC, cited.label),
  cited.at DESC
LIMIT :limit
"""


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _row_to_chunk_match(row: dict[str, Any]) -> ChunkMatch:
    """Map a raw DB result row to a :class:`ChunkMatch`."""
    return ChunkMatch(
        chunk_id=row["chunk_id"],
        rrf_score=float(row["rrf_score"]),
        tool_id=row["tool_id"],
        document_version_id=row["document_version_id"],
        ordinal=int(row["ordinal"]),
        heading_path=list(row["heading_path"]) if row["heading_path"] else [],
        text=str(row["text"]),
        token_count=int(row["token_count"]),
        doc_type=str(row["doc_type"]),
        doc_date=row["doc_date"],
        authoritative=bool(row["authoritative"]),
        restricted=bool(row["restricted"]),
        document_id=row["document_id"],
        path=str(row["path"]),
        title=str(row["title"]) if row["title"] is not None else None,
        adr_status=str(row["adr_status"]) if row["adr_status"] is not None else None,
        url=row.get("url"),
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def hybrid_search(conn: AsyncConnection, params: RetrievalParams) -> list[ChunkMatch]:
    """Run the three-branch hybrid search and return up to 40 fused matches.

    Args:
        conn:   Active async database connection.
        params: Search parameters including the pre-embedded query vector.

    Returns:
        :class:`ChunkMatch` objects ordered by RRF score descending; at most 40.
    """
    bind: dict[str, Any] = {
        "space_id": str(params.space_id),
        "qvec": json.dumps(params.query_vector),
        "q": params.query,
        "can_see_restricted": params.can_see_restricted,
        "tool_id": str(params.tool_id) if params.tool_id is not None else None,
        "include_catalog": params.include_catalog,
        "min_cosine_sim": params.min_cosine_similarity,
    }
    result = await conn.execute(sa.text(_HYBRID_SQL), bind)
    rows = result.mappings().fetchall()
    return [_row_to_chunk_match(dict(row)) for row in rows]


async def introduction_chunks(
    conn: AsyncConnection, tool_id: uuid.UUID, *, can_see_restricted: bool, limit: int
) -> list[ChunkMatch]:
    """Return the start of the tool's index document, or of its README without one."""
    result = await conn.execute(
        sa.text(_INTRODUCTION_SQL),
        {
            "tool_id": str(tool_id),
            "index_re": INDEX_DOCUMENT_RE,
            "can_see_restricted": can_see_restricted,
            "limit": limit,
        },
    )
    return [_row_to_chunk_match(dict(row)) for row in result.mappings().fetchall()]


async def discussed_chunks(
    conn: AsyncConnection,
    conversation_id: uuid.UUID,
    *,
    tool_id: uuid.UUID | None,
    can_see_restricted: bool,
    limit: int,
) -> list[ChunkMatch]:
    """Return what the last two answers cited, so a follow-up question can build on it.

    Every tool that was cited gets a turn before one tool gets a second chunk.
    """
    result = await conn.execute(
        sa.text(_DISCUSSED_SQL),
        {
            "conversation_id": str(conversation_id),
            "tool_id": str(tool_id) if tool_id is not None else None,
            "can_see_restricted": can_see_restricted,
            "limit": limit,
        },
    )
    return [_row_to_chunk_match(dict(row)) for row in result.mappings().fetchall()]
