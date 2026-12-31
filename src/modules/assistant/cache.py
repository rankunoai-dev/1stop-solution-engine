"""Answer cache backed by the ``t_answer_cache`` table (R1.12, ARCHITECTURE §8.2).

Cache entries expire after ``CACHE_TTL_HOURS`` and can be explicitly
invalidated when the underlying chunks are re-ingested.  The cache key is a
deterministic SHA-256 hash of the (space_id, normalised question, scope_tool_id)
triple so structurally identical questions always hit the same entry.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import (
    t_answer_cache,
    t_chunks,
    t_document_versions,
    t_documents,
)

__all__ = [
    "CACHE_TTL_HOURS",
    "CachedAnswer",
    "build_cache_key",
    "cache_lookup",
    "cache_write",
    "invalidate_for_chunks",
]

CACHE_TTL_HOURS: int = 24

# Raise this when answers saved by older code must not be used any more.
# 2: a chosen tool now limits the search to that tool.
# 3: the AI names every tool that fits.
_KEY_VERSION = 3

_WS = re.compile(r"\s+")


def build_cache_key(
    space_id: uuid.UUID,
    question: str,
    scope_tool_id: uuid.UUID | None,
) -> str:
    """Return the SHA-256 hex digest of the normalised question tuple.

    Normalisation: lower-case, collapse whitespace to single spaces, strip
    leading/trailing whitespace.

    Args:
        space_id: UUID of the knowledge space.
        question: Raw question text.
        scope_tool_id: Optional tool UUID that scopes the search.

    Returns:
        64-character lowercase hex string (SHA-256 digest).
    """
    normalised = _WS.sub(" ", question.lower()).strip()
    payload = json.dumps(
        {
            "version": _KEY_VERSION,
            "space_id": str(space_id),
            "normalised_question": normalised,
            "scope_tool_id": str(scope_tool_id) if scope_tool_id is not None else None,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class CachedAnswer:
    """A cached answer plus the context chunks it was built from, in label order."""

    answer: str
    chunk_ids: list[uuid.UUID]


async def cache_lookup(conn: AsyncConnection, cache_key: str) -> CachedAnswer | None:
    """Return the cached answer if a valid (non-expired, non-invalidated) entry exists.

    An entry is treated as a miss when any chunk it was built from has since
    become restricted, been retired, or belongs to a deleted document, so a
    cached answer can never show content the caller could no longer search.

    Args:
        conn: Active async database connection.
        cache_key: Key built by :func:`build_cache_key`.

    Returns:
        The cached answer, or ``None`` on a miss.
    """
    result = await conn.execute(
        sa.select(t_answer_cache.c.answer, t_answer_cache.c.chunk_ids)
        .where(
            t_answer_cache.c.cache_key == cache_key,
            t_answer_cache.c.invalidated_at.is_(None),
            t_answer_cache.c.expires_at > sa.text("now()"),
            ~sa.exists(
                sa.select(t_chunks.c.id)
                .join(
                    t_document_versions,
                    t_document_versions.c.id == t_chunks.c.document_version_id,
                )
                .join(t_documents, t_documents.c.id == t_document_versions.c.document_id)
                .where(
                    t_chunks.c.id == sa.any_(t_answer_cache.c.chunk_ids),
                    sa.or_(
                        t_chunks.c.restricted.is_(True),
                        t_chunks.c.is_active.is_(False),
                        t_documents.c.restricted.is_(True),
                        t_documents.c.is_deleted.is_(True),
                    ),
                )
                .correlate(t_answer_cache)
            ),
        )
        .limit(1)
    )
    row = result.mappings().fetchone()
    if row is None:
        return None
    return CachedAnswer(
        answer=str(row["answer"]),
        chunk_ids=[uuid.UUID(str(c)) for c in row["chunk_ids"]],
    )


async def cache_write(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    cache_key: str,
    answer: str,
    chunk_ids: list[uuid.UUID],
) -> None:
    """Store an answer with a ``CACHE_TTL_HOURS`` TTL.

    A live entry for the same key is kept.  An expired or invalidated entry is
    replaced; otherwise its row would block the question from being cached again.

    Callers must not pass answers built from restricted chunks: the key does
    not record who asked.

    Args:
        conn: Active async database connection.
        space_id: UUID of the knowledge space.
        cache_key: Key built by :func:`build_cache_key`.
        answer: The answer text to cache.
        chunk_ids: Context chunk UUIDs in label order (``[n]`` is item ``n - 1``).
    """
    ins = postgresql.insert(t_answer_cache).values(
        space_id=space_id,
        cache_key=cache_key,
        answer=answer,
        chunk_ids=chunk_ids,
        expires_at=sa.text(f"now() + interval '{CACHE_TTL_HOURS} hours'"),
    )
    stmt = ins.on_conflict_do_update(
        index_elements=["cache_key"],
        set_={
            "answer": ins.excluded.answer,
            "chunk_ids": ins.excluded.chunk_ids,
            "expires_at": ins.excluded.expires_at,
            "created_at": sa.text("now()"),
            "invalidated_at": None,
        },
        where=sa.or_(
            t_answer_cache.c.invalidated_at.is_not(None),
            t_answer_cache.c.expires_at <= sa.text("now()"),
        ),
    )
    await conn.execute(stmt)


async def invalidate_for_chunks(conn: AsyncConnection, chunk_ids: list[uuid.UUID]) -> int:
    """Set ``invalidated_at = now()`` on all cache entries whose ``chunk_ids`` overlap.

    Uses the PostgreSQL ``&&`` (overlap) operator to find entries that share at
    least one chunk with the supplied list.

    Args:
        conn: Active async database connection.
        chunk_ids: List of chunk UUIDs that have changed.

    Returns:
        The number of rows invalidated.
    """
    if not chunk_ids:
        return 0

    result = await conn.execute(
        sa.update(t_answer_cache)
        .where(
            t_answer_cache.c.invalidated_at.is_(None),
            t_answer_cache.c.chunk_ids.overlap(
                sa.cast(
                    sa.literal(chunk_ids),
                    postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
                )
            ),
        )
        .values(invalidated_at=sa.text("now()"))
    )
    return int(result.rowcount)
