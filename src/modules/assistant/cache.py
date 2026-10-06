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

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import t_answer_cache

__all__ = [
    "CACHE_TTL_HOURS",
    "build_cache_key",
    "cache_lookup",
    "cache_write",
    "invalidate_for_chunks",
]

CACHE_TTL_HOURS: int = 24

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
            "space_id": str(space_id),
            "normalised_question": normalised,
            "scope_tool_id": str(scope_tool_id) if scope_tool_id is not None else None,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


async def cache_lookup(conn: AsyncConnection, cache_key: str) -> str | None:
    """Return cached answer text if a valid (non-expired, non-invalidated) entry exists.

    Args:
        conn: Active async database connection.
        cache_key: Key built by :func:`build_cache_key`.

    Returns:
        The cached answer string, or ``None`` on a miss.
    """
    result = await conn.execute(
        sa.select(t_answer_cache.c.answer)
        .where(
            t_answer_cache.c.cache_key == cache_key,
            t_answer_cache.c.invalidated_at.is_(None),
            t_answer_cache.c.expires_at > sa.text("now()"),
        )
        .limit(1)
    )
    row = result.scalar_one_or_none()
    return str(row) if row is not None else None


async def cache_write(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    cache_key: str,
    answer: str,
    chunk_ids: list[uuid.UUID],
) -> None:
    """Insert a new cache entry with a ``CACHE_TTL_HOURS`` TTL.

    Silently skips insertion if a row with the same ``cache_key`` already
    exists (ON CONFLICT DO NOTHING).

    Args:
        conn: Active async database connection.
        space_id: UUID of the knowledge space.
        cache_key: Key built by :func:`build_cache_key`.
        answer: The answer text to cache.
        chunk_ids: List of chunk UUIDs that contributed to this answer.
    """
    stmt = (
        postgresql.insert(t_answer_cache)
        .values(
            space_id=space_id,
            cache_key=cache_key,
            answer=answer,
            chunk_ids=chunk_ids,
            expires_at=sa.text(f"now() + interval '{CACHE_TTL_HOURS} hours'"),
        )
        .on_conflict_do_nothing(index_elements=["cache_key"])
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
