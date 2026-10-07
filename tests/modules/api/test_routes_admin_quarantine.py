"""Unit tests for /api/v1/admin/quarantine routes (R1.14)."""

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


def _make_quarantine_row(*, resolved: bool = False) -> dict:
    return {
        "id": uuid.uuid4(),
        "path": "src/secrets.py",
        "rule": "aws-access-token",
        "line_number": 12,
        "resolved_at": datetime(2026, 1, 1, tzinfo=UTC) if resolved else None,
        "resolved_by": uuid.uuid4() if resolved else None,
        "resolution_note": "Removed key" if resolved else None,
        "created_at": datetime(2025, 12, 1, tzinfo=UTC),
        "source_locator": '{"repo": "rankuno/tool"}',
        "tool_name": "RankPilot",
        "tool_slug": "rankpilot",
    }


@pytest.mark.asyncio
class TestListQuarantine:
    async def test_returns_list(self) -> None:
        from src.modules.api.routes_admin_quarantine import list_quarantine

        conn = _make_conn()
        row = _make_quarantine_row()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row]
        conn.execute.return_value = mock_result

        result = await list_quarantine(
            unresolved_only=False,
            limit=100,
            admin=_make_admin(),
            conn=conn,
        )
        assert len(result) == 1
        assert result[0]["path"] == "src/secrets.py"
        assert result[0]["rule"] == "aws-access-token"
        assert result[0]["tool_slug"] == "rankpilot"
        assert result[0]["resolved_at"] is None

    async def test_resolved_item_formatted(self) -> None:
        from src.modules.api.routes_admin_quarantine import list_quarantine

        conn = _make_conn()
        row = _make_quarantine_row(resolved=True)
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row]
        conn.execute.return_value = mock_result

        result = await list_quarantine(
            unresolved_only=False,
            limit=100,
            admin=_make_admin(),
            conn=conn,
        )
        assert result[0]["resolved_at"] is not None
        assert result[0]["resolution_note"] == "Removed key"

    async def test_empty_list(self) -> None:
        from src.modules.api.routes_admin_quarantine import list_quarantine

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn.execute.return_value = mock_result

        result = await list_quarantine(
            unresolved_only=True,
            limit=100,
            admin=_make_admin(),
            conn=conn,
        )
        assert result == []


@pytest.mark.asyncio
class TestResolveQuarantineItem:
    async def test_resolve_success(self) -> None:
        from src.modules.api.routes_admin_quarantine import (
            ResolveBody,
            resolve_quarantine_item,
        )

        item_id = uuid.uuid4()
        conn = _make_conn()

        # First execute: SELECT (found, unresolved)
        sel_row = MagicMock()
        sel_row.__getitem__ = lambda self, key: {  # type: ignore[override]
            "id": item_id,
            "path": "src/secrets.py",
            "rule": "aws-access-token",
            "line_number": 3,
            "resolved_at": None,
            "resolved_by": None,
            "resolution_note": None,
            "created_at": datetime(2025, 12, 1, tzinfo=UTC),
            "source_id": uuid.uuid4(),
        }[key]
        sel_result = MagicMock()
        sel_result.mappings.return_value.fetchone.return_value = sel_row

        # Second execute: UPDATE (returns None)
        upd_result = MagicMock()
        upd_result.mappings.return_value.fetchone.return_value = None

        # Third execute: audit record INSERT
        audit_result = MagicMock()

        # Fourth execute: SELECT updated row
        upd_row = _make_quarantine_row(resolved=True)
        upd_row["id"] = item_id
        updated_result = MagicMock()
        updated_result.mappings.return_value.one.return_value = upd_row

        conn.execute.side_effect = [sel_result, upd_result, audit_result, updated_result]

        result = await resolve_quarantine_item(
            item_id=item_id,
            body=ResolveBody(note="Secret removed from upstream"),
            admin=_make_admin(),
            conn=conn,
        )
        assert result["resolved_at"] is not None
        assert conn.execute.await_count == 4

    async def test_404_when_not_found(self) -> None:
        from fastapi import HTTPException

        from src.modules.api.routes_admin_quarantine import (
            ResolveBody,
            resolve_quarantine_item,
        )

        conn = _make_conn()
        not_found = MagicMock()
        not_found.mappings.return_value.fetchone.return_value = None
        conn.execute.return_value = not_found

        with pytest.raises(HTTPException) as exc:
            await resolve_quarantine_item(
                item_id=uuid.uuid4(),
                body=ResolveBody(note=""),
                admin=_make_admin(),
                conn=conn,
            )
        assert exc.value.status_code == 404

    async def test_422_when_already_resolved(self) -> None:
        from fastapi import HTTPException

        from src.modules.api.routes_admin_quarantine import (
            ResolveBody,
            resolve_quarantine_item,
        )

        item_id = uuid.uuid4()
        conn = _make_conn()
        already_resolved = MagicMock()
        row = MagicMock()
        row.__getitem__ = lambda self, key: {  # type: ignore[override]
            "resolved_at": datetime(2026, 1, 1, tzinfo=UTC),
        }[key]
        already_resolved.mappings.return_value.fetchone.return_value = row
        conn.execute.return_value = already_resolved

        with pytest.raises(HTTPException) as exc:
            await resolve_quarantine_item(
                item_id=item_id,
                body=ResolveBody(note=""),
                admin=_make_admin(),
                conn=conn,
            )
        assert exc.value.status_code == 422
