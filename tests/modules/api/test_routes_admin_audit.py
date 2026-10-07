"""Unit tests for /api/v1/admin/audit routes (R1.14)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.modules.platform.auth import UserRow


def _make_admin() -> UserRow:
    return UserRow(
        id=uuid.uuid4(),
        email="admin@rankuno.com",
        display_name="Admin",
        role="admin",
        is_active=True,
    )


def _make_conn() -> AsyncMock:
    return AsyncMock()


def _make_audit_row(
    *,
    action: str = "login.code_verified",
    actor_user_id: uuid.UUID | None = None,
) -> dict:
    return {
        "id": 42,
        "at": datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
        "actor_user_id": actor_user_id or uuid.uuid4(),
        "actor_email": "admin@rankuno.com",
        "actor_name": "Admin",
        "action": action,
        "target": "user:abc123",
        "detail": {"ip": "127.0.0.1"},
    }


@pytest.mark.asyncio
class TestListAudit:
    async def test_returns_list(self) -> None:
        from src.modules.api.routes_admin_audit import list_audit

        conn = _make_conn()
        row = _make_audit_row()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row]
        conn.execute.return_value = mock_result

        result = await list_audit(
            action=None,
            actor_user_id=None,
            limit=100,
            admin=_make_admin(),
            conn=conn,
        )
        assert len(result) == 1
        assert result[0]["action"] == "login.code_verified"
        assert result[0]["id"] == 42
        assert result[0]["detail"] == {"ip": "127.0.0.1"}

    async def test_system_event_has_no_actor(self) -> None:
        from src.modules.api.routes_admin_audit import list_audit

        conn = _make_conn()
        row = _make_audit_row(actor_user_id=None)
        row["actor_user_id"] = None
        row["actor_email"] = None
        row["actor_name"] = None
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row]
        conn.execute.return_value = mock_result

        result = await list_audit(
            action=None,
            actor_user_id=None,
            limit=100,
            admin=_make_admin(),
            conn=conn,
        )
        assert result[0]["actor_user_id"] is None
        assert result[0]["actor_email"] is None

    async def test_empty_list(self) -> None:
        from src.modules.api.routes_admin_audit import list_audit

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn.execute.return_value = mock_result

        result = await list_audit(
            action="quarantine",
            actor_user_id=None,
            limit=50,
            admin=_make_admin(),
            conn=conn,
        )
        assert result == []

    async def test_limit_capped_at_500(self) -> None:
        from src.modules.api.routes_admin_audit import list_audit

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn.execute.return_value = mock_result

        await list_audit(
            action=None,
            actor_user_id=None,
            limit=9999,
            admin=_make_admin(),
            conn=conn,
        )
        # Verify the SQL was called with limit capped
        call_params = conn.execute.call_args[0][1]
        assert call_params["limit"] == 500

    async def test_at_field_is_iso_string(self) -> None:
        from src.modules.api.routes_admin_audit import list_audit

        conn = _make_conn()
        row = _make_audit_row()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row]
        conn.execute.return_value = mock_result

        result = await list_audit(
            action=None,
            actor_user_id=None,
            limit=10,
            admin=_make_admin(),
            conn=conn,
        )
        assert isinstance(result[0]["at"], str)
        assert "2026" in result[0]["at"]
