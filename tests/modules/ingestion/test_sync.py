"""Unit tests for src.modules.ingestion.sync.

Covers job-kind constants, handler registration, and enqueue helper without
a real database.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

from src.modules.ingestion.sync import SYNC_SOURCE_KIND, enqueue_sync_source, register_handlers
from src.modules.platform import jobs


class TestSyncConstants:
    def test_kind_is_string(self):
        assert isinstance(SYNC_SOURCE_KIND, str)

    def test_kind_has_expected_prefix(self):
        assert SYNC_SOURCE_KIND.startswith("ingestion.")

    def test_kind_value(self):
        assert SYNC_SOURCE_KIND == "ingestion.sync_source"


class TestRegisterHandlers:
    def test_registers_sync_source_kind(self):
        jobs.clear_handlers()
        register_handlers()
        assert SYNC_SOURCE_KIND in jobs._HANDLERS  # noqa: SLF001
        jobs.clear_handlers()

    def test_handler_is_callable(self):
        jobs.clear_handlers()
        register_handlers()
        handler = jobs._HANDLERS[SYNC_SOURCE_KIND]  # noqa: SLF001
        assert callable(handler)
        jobs.clear_handlers()

    def test_register_idempotent(self):
        jobs.clear_handlers()
        register_handlers()
        register_handlers()
        assert SYNC_SOURCE_KIND in jobs._HANDLERS  # noqa: SLF001
        jobs.clear_handlers()


class TestEnqueueSyncSource:
    async def test_calls_jobs_enqueue_with_source_id(self):
        """enqueue_sync_source delegates to jobs.enqueue with the right payload."""
        source_id = uuid.uuid4()
        expected_job_id = uuid.uuid4()
        conn = AsyncMock()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=expected_job_id
        ) as mock_enqueue:
            result = await enqueue_sync_source(conn, source_id)

        assert result == expected_job_id
        mock_enqueue.assert_called_once()
        call_args = mock_enqueue.call_args
        assert call_args.args[1] == SYNC_SOURCE_KIND
        assert call_args.args[2] == {"source_id": str(source_id)}

    async def test_idempotency_key_contains_source_id(self):
        source_id = uuid.uuid4()
        conn = AsyncMock()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=uuid.uuid4()
        ) as mock_enqueue:
            await enqueue_sync_source(conn, source_id)

        key = mock_enqueue.call_args.kwargs["idempotency_key"]
        assert str(source_id) in key
