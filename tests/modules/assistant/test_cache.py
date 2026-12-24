"""Tests for src.modules.assistant.cache (R1.12).

Unit tests cover ``build_cache_key`` determinism and normalisation.
Integration tests cover the full DB-backed cache operations.
"""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.assistant.cache import (
    CACHE_TTL_HOURS,
    build_cache_key,
    cache_lookup,
    cache_write,
    invalidate_for_chunks,
)
from src.modules.platform.tables import t_answer_cache, t_spaces

# ---------------------------------------------------------------------------
# build_cache_key — unit tests (no DB)
# ---------------------------------------------------------------------------


class TestBuildCacheKey:
    def test_deterministic(self) -> None:
        sid = uuid.uuid4()
        k1 = build_cache_key(sid, "hello world", None)
        k2 = build_cache_key(sid, "hello world", None)
        assert k1 == k2

    def test_different_questions_differ(self) -> None:
        sid = uuid.uuid4()
        k1 = build_cache_key(sid, "question A", None)
        k2 = build_cache_key(sid, "question B", None)
        assert k1 != k2

    def test_normalises_whitespace(self) -> None:
        sid = uuid.uuid4()
        k1 = build_cache_key(sid, "  hello   world  ", None)
        k2 = build_cache_key(sid, "hello world", None)
        assert k1 == k2

    def test_normalises_case(self) -> None:
        sid = uuid.uuid4()
        k1 = build_cache_key(sid, "Hello World", None)
        k2 = build_cache_key(sid, "hello world", None)
        assert k1 == k2

    def test_scope_tool_id_none_vs_uuid(self) -> None:
        sid = uuid.uuid4()
        tid = uuid.uuid4()
        k_none = build_cache_key(sid, "q", None)
        k_uuid = build_cache_key(sid, "q", tid)
        assert k_none != k_uuid

    def test_different_space_ids_differ(self) -> None:
        k1 = build_cache_key(uuid.uuid4(), "q", None)
        k2 = build_cache_key(uuid.uuid4(), "q", None)
        assert k1 != k2

    def test_returns_64_char_hex(self) -> None:
        key = build_cache_key(uuid.uuid4(), "test", None)
        assert len(key) == 64
        assert all(c in "0123456789abcdef" for c in key)

    def test_scope_tool_id_same_uuid_same_key(self) -> None:
        sid = uuid.uuid4()
        tid = uuid.uuid4()
        k1 = build_cache_key(sid, "q", tid)
        k2 = build_cache_key(sid, "q", tid)
        assert k1 == k2


# ---------------------------------------------------------------------------
# invalidate_for_chunks — unit tests (no DB)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestInvalidateForChunksUnit:
    async def test_empty_list_returns_zero_without_db(self) -> None:
        """Empty chunk_ids short-circuits before any DB call."""
        from unittest.mock import AsyncMock  # noqa: PLC0415

        conn = AsyncMock()
        result = await invalidate_for_chunks(conn, [])
        assert result == 0
        conn.execute.assert_not_called()

    async def test_non_empty_list_executes_update(self) -> None:
        """Non-empty chunk list issues an UPDATE and returns rowcount."""
        from unittest.mock import AsyncMock, MagicMock  # noqa: PLC0415

        conn = AsyncMock()
        update_result = MagicMock()
        update_result.rowcount = 2
        conn.execute.return_value = update_result

        count = await invalidate_for_chunks(conn, [uuid.uuid4(), uuid.uuid4()])
        assert count == 2
        conn.execute.assert_called_once()


# ---------------------------------------------------------------------------
# Integration tests — require a running Postgres DB
# ---------------------------------------------------------------------------


async def _create_space(conn: AsyncConnection) -> uuid.UUID:
    """Insert a test space and return its id."""
    space_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_spaces).values(id=space_id, slug=f"test-{space_id}", name="Test Space")
    )
    return space_id


@pytest.mark.integration
class TestCacheLookupMiss:
    async def test_miss_returns_none(self, db_conn: AsyncConnection) -> None:
        missing_key = build_cache_key(uuid.uuid4(), "totally unknown question", None)
        result = await cache_lookup(db_conn, missing_key)
        assert result is None


@pytest.mark.integration
class TestCacheWriteThenLookup:
    async def test_write_then_lookup_returns_answer(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        key = build_cache_key(space_id, "what is rankuno?", None)
        chunk_ids = [uuid.uuid4()]

        await cache_write(db_conn, space_id, key, "RankUno is a platform.", chunk_ids)
        result = await cache_lookup(db_conn, key)
        assert result is not None
        assert result.answer == "RankUno is a platform."
        assert result.chunk_ids == chunk_ids

    async def test_duplicate_write_is_silent(self, db_conn: AsyncConnection) -> None:
        """Second write with the same key must not raise."""
        space_id = await _create_space(db_conn)
        key = build_cache_key(space_id, "unique question", None)
        chunk_ids = [uuid.uuid4()]

        await cache_write(db_conn, space_id, key, "first answer", chunk_ids)
        # Second write should silently do nothing
        await cache_write(db_conn, space_id, key, "second answer", chunk_ids)
        result = await cache_lookup(db_conn, key)
        # The original answer wins
        assert result is not None
        assert result.answer == "first answer"


@pytest.mark.integration
class TestCacheExpiry:
    async def test_expired_entry_returns_none(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        key = build_cache_key(space_id, "expired question xyz", None)
        # Insert with an already-past expiry
        await db_conn.execute(
            sa.insert(t_answer_cache).values(
                space_id=space_id,
                cache_key=key,
                answer="stale answer",
                chunk_ids=[],
                expires_at=sa.text("now() - interval '1 second'"),
            )
        )
        result = await cache_lookup(db_conn, key)
        assert result is None

    async def test_expired_entry_is_replaced(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        key = build_cache_key(space_id, "asked again after a day", None)
        await cache_write(db_conn, space_id, key, "old", [])
        await db_conn.execute(
            sa.update(t_answer_cache)
            .where(t_answer_cache.c.cache_key == key)
            .values(expires_at=sa.text("now() - interval '1 second'"))
        )
        await cache_write(db_conn, space_id, key, "new", [])
        result = await cache_lookup(db_conn, key)
        assert result is not None
        assert result.answer == "new"


@pytest.mark.integration
class TestCacheInvalidated:
    async def test_invalidated_entry_returns_none(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        key = build_cache_key(space_id, "invalidated question", None)
        # Insert with invalidated_at set
        await db_conn.execute(
            sa.insert(t_answer_cache).values(
                space_id=space_id,
                cache_key=key,
                answer="invalidated answer",
                chunk_ids=[],
                expires_at=sa.text(f"now() + interval '{CACHE_TTL_HOURS} hours'"),
                invalidated_at=sa.text("now()"),
            )
        )
        result = await cache_lookup(db_conn, key)
        assert result is None


@pytest.mark.integration
class TestInvalidateForChunks:
    async def test_overlapping_chunks_are_invalidated(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        chunk_id = uuid.uuid4()
        key = build_cache_key(space_id, "will be invalidated", None)

        await cache_write(db_conn, space_id, key, "some answer", [chunk_id])
        count = await invalidate_for_chunks(db_conn, [chunk_id])
        assert count >= 1
        # Lookup should now miss
        result = await cache_lookup(db_conn, key)
        assert result is None

    async def test_empty_chunk_list_returns_zero(self, db_conn: AsyncConnection) -> None:
        count = await invalidate_for_chunks(db_conn, [])
        assert count == 0

    async def test_non_overlapping_chunks_not_affected(self, db_conn: AsyncConnection) -> None:
        space_id = await _create_space(db_conn)
        chunk_id = uuid.uuid4()
        other_chunk_id = uuid.uuid4()
        key = build_cache_key(space_id, "untouched entry", None)

        await cache_write(db_conn, space_id, key, "answer stays", [chunk_id])
        count = await invalidate_for_chunks(db_conn, [other_chunk_id])
        assert count == 0
        result = await cache_lookup(db_conn, key)
        assert result is not None
        assert result.answer == "answer stays"
