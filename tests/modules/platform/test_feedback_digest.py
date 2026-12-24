"""Tests for src.modules.platform.feedback_digest (R1.15)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.modules.platform.feedback_digest import (
    FEEDBACK_DIGEST_KIND,
    _adjust_chunk_scores,
    _build_stats,
    _handle_feedback_digest,
    _invalidate_caches,
    _last_window_to,
    register_handlers,
)
from src.modules.platform.jobs import _HANDLERS, ClaimedJob, clear_handlers

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn(*results: Any) -> AsyncMock:
    """Return a mocked AsyncConnection whose execute() returns results in order."""
    conn = AsyncMock()
    conn.execute.side_effect = list(results)
    return conn


def _scalar_result(value: Any) -> MagicMock:
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _mappings_result(rows: list[dict[str, Any]]) -> MagicMock:
    r = MagicMock()
    r.mappings.return_value.fetchall.return_value = rows
    return r


def _fetchall_result(rows: list[tuple[Any, ...]]) -> MagicMock:
    r = MagicMock()
    r.fetchall.return_value = rows
    return r


# ---------------------------------------------------------------------------
# register_handlers
# ---------------------------------------------------------------------------


class TestRegisterHandlers:
    def setup_method(self) -> None:
        clear_handlers()

    def teardown_method(self) -> None:
        clear_handlers()

    def test_registers_kind(self) -> None:
        register_handlers()
        assert FEEDBACK_DIGEST_KIND in _HANDLERS


# ---------------------------------------------------------------------------
# _last_window_to
# ---------------------------------------------------------------------------


class TestLastWindowTo:
    @pytest.mark.asyncio
    async def test_missing_key_returns_epoch(self) -> None:
        conn = _make_conn(_scalar_result(None))
        result = await _last_window_to(conn)
        assert result == datetime(2000, 1, 1, tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_existing_key_parsed(self) -> None:
        ts = "2026-09-01T00:00:00+00:00"
        conn = _make_conn(_scalar_result(ts))
        result = await _last_window_to(conn)
        assert result.year == 2026
        assert result.month == 9


# ---------------------------------------------------------------------------
# _invalidate_caches
# ---------------------------------------------------------------------------


class TestInvalidateCaches:
    @pytest.mark.asyncio
    async def test_no_message_ids_skips_db(self) -> None:
        conn = AsyncMock()
        result = await _invalidate_caches(conn, [])
        conn.execute.assert_not_called()
        assert result == []

    @pytest.mark.asyncio
    async def test_requires_two_negatives_per_cached_answer(self) -> None:
        """The threshold is applied per cached answer in SQL, not per message."""
        msg_id = uuid.uuid4()
        conn = _make_conn(_fetchall_result([]))
        assert await _invalidate_caches(conn, [msg_id]) == []
        params = conn.execute.call_args.args[1]
        assert params == {"msg_ids": [str(msg_id)], "min_negatives": 2}

    @pytest.mark.asyncio
    async def test_returns_and_invalidates_matching_caches(self) -> None:
        cache_id = uuid.uuid4()
        msg_id = uuid.uuid4()
        # First execute: SELECT matching cache rows; second: UPDATE invalidated_at
        conn = _make_conn(
            _fetchall_result([(cache_id,)]),
            MagicMock(),  # UPDATE result (unused)
        )
        result = await _invalidate_caches(conn, [msg_id, msg_id])
        assert result == [cache_id]
        assert conn.execute.await_count == 2

    @pytest.mark.asyncio
    async def test_no_matching_caches_skips_update(self) -> None:
        msg_id = uuid.uuid4()
        conn = _make_conn(_fetchall_result([]))
        result = await _invalidate_caches(conn, [msg_id, msg_id])
        assert result == []
        assert conn.execute.await_count == 1  # SELECT only


# ---------------------------------------------------------------------------
# _adjust_chunk_scores
# ---------------------------------------------------------------------------


class TestAdjustChunkScores:
    @pytest.mark.asyncio
    async def test_empty_rows_no_db_calls(self) -> None:
        conn = AsyncMock()
        updates = await _adjust_chunk_scores(conn, [], [])
        conn.execute.assert_not_called()
        assert updates == []

    @pytest.mark.asyncio
    async def test_negative_citation_decrements(self) -> None:
        chunk_id = str(uuid.uuid4())
        neg_rows: list[dict[str, Any]] = [{"chunk_ids": [chunk_id], "message_id": None}]
        conn = AsyncMock()
        updates = await _adjust_chunk_scores(conn, neg_rows, [])
        conn.execute.assert_called_once()
        assert updates[0]["chunk_id"] == chunk_id
        assert updates[0]["delta"] == pytest.approx(-0.1)

    @pytest.mark.asyncio
    async def test_positive_citation_increments(self) -> None:
        chunk_id = str(uuid.uuid4())
        pos_rows: list[dict[str, Any]] = [{"chunk_ids": [chunk_id]}]
        conn = AsyncMock()
        updates = await _adjust_chunk_scores(conn, [], pos_rows)
        assert updates[0]["delta"] == pytest.approx(0.1)

    @pytest.mark.asyncio
    async def test_equal_neg_pos_no_update(self) -> None:
        chunk_id = str(uuid.uuid4())
        neg_rows: list[dict[str, Any]] = [{"chunk_ids": [chunk_id], "message_id": None}]
        pos_rows: list[dict[str, Any]] = [{"chunk_ids": [chunk_id]}]
        conn = AsyncMock()
        updates = await _adjust_chunk_scores(conn, neg_rows, pos_rows)
        conn.execute.assert_not_called()
        assert updates == []


# ---------------------------------------------------------------------------
# _build_stats
# ---------------------------------------------------------------------------


class TestBuildStats:
    def test_by_tool_counts(self) -> None:
        tool_id = str(uuid.uuid4())
        neg_rows: list[dict[str, Any]] = [
            {"tool_id": tool_id, "reason": "too vague", "chunk_ids": []},
            {"tool_id": tool_id, "reason": None, "chunk_ids": []},
        ]
        stats = _build_stats(neg_rows, [])
        assert stats["by_tool"][0]["tool_id"] == tool_id
        assert stats["by_tool"][0]["neg"] == 2

    def test_top_neg_chunks(self) -> None:
        cid = str(uuid.uuid4())
        neg_rows: list[dict[str, Any]] = [
            {"tool_id": None, "reason": None, "chunk_ids": [cid]},
            {"tool_id": None, "reason": None, "chunk_ids": [cid]},
        ]
        stats = _build_stats(neg_rows, [])
        assert stats["top_neg_chunks"][0]["chunk_id"] == cid
        assert stats["top_neg_chunks"][0]["neg_citation_count"] == 2

    def test_sample_reasons_collected(self) -> None:
        neg_rows: list[dict[str, Any]] = [
            {"tool_id": None, "reason": "bad answer", "chunk_ids": []},
            {"tool_id": None, "reason": "outdated", "chunk_ids": []},
        ]
        stats = _build_stats(neg_rows, [])
        assert "bad answer" in stats["sample_reasons"]
        assert "outdated" in stats["sample_reasons"]

    def test_none_reason_excluded(self) -> None:
        neg_rows: list[dict[str, Any]] = [{"tool_id": None, "reason": None, "chunk_ids": []}]
        stats = _build_stats(neg_rows, [])
        assert stats["sample_reasons"] == []


# ---------------------------------------------------------------------------
# _handle_feedback_digest — smoke test (mocks transaction context)
# ---------------------------------------------------------------------------


class TestHandleFeedbackDigest:
    @pytest.mark.asyncio
    async def test_calls_transaction(self) -> None:
        job = ClaimedJob(
            id=uuid.uuid4(),
            kind=FEEDBACK_DIGEST_KIND,
            payload={},
            attempts=1,
            max_attempts=3,
        )
        with patch("src.modules.platform.feedback_digest.transaction") as mock_tx:
            conn = AsyncMock()
            # Make _last_window_to return epoch, neg/pos queries return empty,
            # cache select return empty, digest INSERT succeed, settings upsert succeed,
            # audit INSERT succeed.
            conn.execute.return_value = _mappings_result([])
            # empty neg_rows → no msg_ids → _invalidate_caches exits early (no call)
            # empty neg/pos  → _adjust_chunk_scores exits early (no call)
            conn.execute.side_effect = [
                _scalar_result(None),  # _last_window_to
                _mappings_result([]),  # _load_negative_feedback
                _mappings_result([]),  # _load_positive_feedback
                MagicMock(),  # INSERT feedback_digests
                MagicMock(),  # UPSERT settings_kv
                MagicMock(),  # INSERT audit_log
            ]
            mock_tx.return_value.__aenter__ = AsyncMock(return_value=conn)
            mock_tx.return_value.__aexit__ = AsyncMock(return_value=False)

            await _handle_feedback_digest(job)
            mock_tx.assert_called_once()
