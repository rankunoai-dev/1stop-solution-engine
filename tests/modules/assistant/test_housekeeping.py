"""Tests for src.modules.assistant.housekeeping (R1.12)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.assistant.housekeeping import (
    CONTENT_RETENTION_DAYS,
    HOUSEKEEPING_KIND,
    register_handlers,
)
from src.modules.platform import jobs
from src.modules.platform.tables import t_conversations, t_messages, t_spaces, t_users

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _create_space(conn: AsyncConnection, slug: str = "internal") -> uuid.UUID:
    space_id = uuid.uuid4()
    await conn.execute(sa.insert(t_spaces).values(id=space_id, slug=slug, name="Test Space"))
    return space_id


async def _create_user(conn: AsyncConnection, email: str) -> uuid.UUID:
    user_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_users).values(id=user_id, email=email, role="staff", is_active=True)
    )
    return user_id


async def _create_conversation(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    user_id: uuid.UUID,
) -> uuid.UUID:
    conv_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_conversations).values(
            id=conv_id,
            space_id=space_id,
            user_id=user_id,
            channel="web",
        )
    )
    return conv_id


async def _insert_message(
    conn: AsyncConnection,
    conversation_id: uuid.UUID,
    content: str | None,
    created_at: datetime,
) -> uuid.UUID:
    msg_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_messages).values(
            id=msg_id,
            conversation_id=conversation_id,
            role="assistant",
            content=content,
            created_at=created_at,
        )
    )
    return msg_id


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


class TestRegisterHandlers:
    def test_registers_housekeeping_kind(self) -> None:
        jobs.clear_handlers()
        register_handlers()
        # Access the internal registry to confirm registration
        assert HOUSEKEEPING_KIND in jobs._HANDLERS  # noqa: SLF001
        jobs.clear_handlers()


@pytest.mark.asyncio
class TestHandleHousekeepingUnit:
    async def test_executes_update_and_logs(self) -> None:
        """_handle_housekeeping runs an UPDATE against the mocked connection."""
        from contextlib import asynccontextmanager  # noqa: PLC0415
        from unittest.mock import AsyncMock, MagicMock, patch  # noqa: PLC0415

        from src.modules.assistant.housekeeping import _handle_housekeeping  # noqa: PLC0415

        mock_conn = AsyncMock()
        update_result = MagicMock()
        update_result.rowcount = 5
        mock_conn.execute.return_value = update_result

        @asynccontextmanager  # type: ignore[arg-type]
        async def _fake_tx():  # type: ignore[no-untyped-def]
            yield mock_conn

        fake_job = jobs.ClaimedJob(
            id=uuid.uuid4(),
            kind=HOUSEKEEPING_KIND,
            payload={},
            attempts=1,
            max_attempts=3,
        )

        with patch("src.modules.assistant.housekeeping.transaction", _fake_tx):
            await _handle_housekeeping(fake_job)

        assert mock_conn.execute.call_count == 3  # messages, feedback, login codes
        first_sql = str(mock_conn.execute.call_args_list[0][0][0])
        second_sql = str(mock_conn.execute.call_args_list[1][0][0])
        assert "messages" in first_sql
        assert "feedback" in second_sql


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestHousekeepingNullifiesOldContent:
    async def test_old_message_content_is_nullified(self, db_conn: AsyncConnection) -> None:
        """Messages older than CONTENT_RETENTION_DAYS have their content set to NULL."""
        from src.modules.assistant.housekeeping import _handle_housekeeping  # noqa: PLC0415

        space_id = await _create_space(db_conn, slug=f"hk-{uuid.uuid4()}")
        user_id = await _create_user(db_conn, f"hk-old-{uuid.uuid4()}@test.com")
        conv_id = await _create_conversation(db_conn, space_id, user_id)

        old_date = datetime.now(UTC) - timedelta(days=CONTENT_RETENTION_DAYS + 1)
        msg_id = await _insert_message(db_conn, conv_id, "old content", old_date)

        fake_job = jobs.ClaimedJob(
            id=uuid.uuid4(),
            kind=HOUSEKEEPING_KIND,
            payload={},
            attempts=1,
            max_attempts=3,
        )

        # Patch transaction() to use our test connection
        from contextlib import asynccontextmanager  # noqa: PLC0415

        @asynccontextmanager
        async def _fake_tx():  # type: ignore[no-untyped-def]
            yield db_conn

        import src.modules.assistant.housekeeping as hk_module  # noqa: PLC0415

        original_transaction = hk_module.transaction
        hk_module.transaction = _fake_tx  # type: ignore[assignment]
        try:
            await _handle_housekeeping(fake_job)
        finally:
            hk_module.transaction = original_transaction  # type: ignore[assignment]

        result = await db_conn.execute(
            sa.select(t_messages.c.content).where(t_messages.c.id == msg_id)
        )
        assert result.scalar_one_or_none() is None

    @pytest.mark.parametrize("content", ["old plan", None])
    async def test_old_plans_are_removed_and_recent_ones_kept(
        self, db_conn: AsyncConnection, monkeypatch: pytest.MonkeyPatch, content: str | None
    ) -> None:
        """What the agent saved with a message goes too, also if the text is gone already."""
        from contextlib import asynccontextmanager  # noqa: PLC0415

        import src.modules.assistant.housekeeping as hk_module  # noqa: PLC0415

        space_id = await _create_space(db_conn, slug=f"hk3-{uuid.uuid4()}")
        user_id = await _create_user(db_conn, f"hk-plans-{uuid.uuid4()}@test.com")
        conv_id = await _create_conversation(db_conn, space_id, user_id)
        now = datetime.now(UTC)
        old = await _insert_message(
            db_conn, conv_id, content, now - timedelta(days=CONTENT_RETENTION_DAYS + 1)
        )
        recent = await _insert_message(
            db_conn, conv_id, "new plan", now - timedelta(days=CONTENT_RETENTION_DAYS - 1)
        )
        details = {"plans": [{"goal": "A private plan"}]}
        await db_conn.execute(
            sa.update(t_messages).where(t_messages.c.id.in_([old, recent])).values(details=details)
        )

        @asynccontextmanager
        async def _fake_tx():  # type: ignore[no-untyped-def]
            yield db_conn

        monkeypatch.setattr(hk_module, "transaction", _fake_tx)
        await hk_module._handle_housekeeping(
            jobs.ClaimedJob(
                id=uuid.uuid4(), kind=HOUSEKEEPING_KIND, payload={}, attempts=1, max_attempts=3
            )
        )

        rows = await db_conn.execute(
            sa.select(t_messages.c.id, t_messages.c.content, t_messages.c.details).where(
                t_messages.c.id.in_([old, recent])
            )
        )
        assert {row.id: (row.content, row.details) for row in rows} == {
            old: (None, None),
            recent: ("new plan", details),
        }

    async def test_recent_message_content_is_kept(self, db_conn: AsyncConnection) -> None:
        """Messages younger than CONTENT_RETENTION_DAYS keep their content."""
        from src.modules.assistant.housekeeping import _handle_housekeeping  # noqa: PLC0415

        space_id = await _create_space(db_conn, slug=f"hk2-{uuid.uuid4()}")
        user_id = await _create_user(db_conn, f"hk-recent-{uuid.uuid4()}@test.com")
        conv_id = await _create_conversation(db_conn, space_id, user_id)

        recent_date = datetime.now(UTC) - timedelta(days=CONTENT_RETENTION_DAYS - 1)
        msg_id = await _insert_message(db_conn, conv_id, "recent content", recent_date)

        fake_job = jobs.ClaimedJob(
            id=uuid.uuid4(),
            kind=HOUSEKEEPING_KIND,
            payload={},
            attempts=1,
            max_attempts=3,
        )

        from contextlib import asynccontextmanager  # noqa: PLC0415

        @asynccontextmanager
        async def _fake_tx():  # type: ignore[no-untyped-def]
            yield db_conn

        import src.modules.assistant.housekeeping as hk_module  # noqa: PLC0415

        original_transaction = hk_module.transaction
        hk_module.transaction = _fake_tx  # type: ignore[assignment]
        try:
            await _handle_housekeeping(fake_job)
        finally:
            hk_module.transaction = original_transaction  # type: ignore[assignment]

        result = await db_conn.execute(
            sa.select(t_messages.c.content).where(t_messages.c.id == msg_id)
        )
        assert result.scalar_one_or_none() == "recent content"
