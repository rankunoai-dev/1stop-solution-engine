"""Tests for GET /api/v1/tools (R1.13).

Unit tests call the route handler directly with mocked DB connections so no
running Postgres instance is required.  Integration tests (marked
``@pytest.mark.integration``) hit the real database.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import t_login_codes, t_spaces, t_tools, t_users

# ---------------------------------------------------------------------------
# Unit tests — no DB required
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestListToolsUnit:
    async def test_returns_empty_when_no_internal_space(self) -> None:
        """list_tools returns [] when the internal space does not exist."""
        from src.modules.api.routes_tools import list_tools  # noqa: PLC0415

        mock_conn = AsyncMock()
        space_result = MagicMock()
        space_result.scalar_one_or_none.return_value = None
        mock_conn.execute.return_value = space_result

        result = await list_tools(user=MagicMock(), conn=mock_conn)

        assert result == []
        mock_conn.execute.assert_called_once()

    async def test_returns_formatted_tool_rows(self) -> None:
        """list_tools returns id/name/slug/summary for each tool row."""
        from src.modules.api.routes_tools import list_tools  # noqa: PLC0415

        tool_id = uuid.uuid4()
        space_id = uuid.uuid4()

        mock_conn = AsyncMock()

        space_result = MagicMock()
        space_result.scalar_one_or_none.return_value = space_id

        tools_result = MagicMock()
        tools_result.mappings.return_value = [
            {
                "id": tool_id,
                "name": "Rank Engine",
                "slug": "rank-engine",
                "summary": "Ranks things",
            }
        ]

        mock_conn.execute.side_effect = [space_result, tools_result]

        result = await list_tools(user=MagicMock(), conn=mock_conn)

        assert len(result) == 1
        assert result[0]["id"] == str(tool_id)
        assert result[0]["name"] == "Rank Engine"
        assert result[0]["slug"] == "rank-engine"
        assert result[0]["summary"] == "Ranks things"

    async def test_null_summary_passes_through_as_none(self) -> None:
        """list_tools preserves None for tools with no summary."""
        from src.modules.api.routes_tools import list_tools  # noqa: PLC0415

        space_id = uuid.uuid4()

        mock_conn = AsyncMock()

        space_result = MagicMock()
        space_result.scalar_one_or_none.return_value = space_id

        tools_result = MagicMock()
        tools_result.mappings.return_value = [
            {
                "id": uuid.uuid4(),
                "name": "Beta Tool",
                "slug": "beta-tool",
                "summary": None,
            }
        ]

        mock_conn.execute.side_effect = [space_result, tools_result]

        result = await list_tools(user=MagicMock(), conn=mock_conn)

        assert result[0]["summary"] is None

    async def test_empty_tools_list_returns_empty(self) -> None:
        """list_tools returns [] when the space exists but has no tools."""
        from src.modules.api.routes_tools import list_tools  # noqa: PLC0415

        mock_conn = AsyncMock()

        space_result = MagicMock()
        space_result.scalar_one_or_none.return_value = uuid.uuid4()

        tools_result = MagicMock()
        tools_result.mappings.return_value = []

        mock_conn.execute.side_effect = [space_result, tools_result]

        result = await list_tools(user=MagicMock(), conn=mock_conn)

        assert result == []


# ---------------------------------------------------------------------------
# Integration tests — require a running Postgres DB + docker compose up -d db
# ---------------------------------------------------------------------------


async def _create_user(conn: AsyncConnection, email: str) -> uuid.UUID:
    user_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_users).values(id=user_id, email=email, role="staff", is_active=True)
    )
    return user_id


async def _login(conn: AsyncConnection, email: str) -> None:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from src.modules.platform.auth import _generate_otp, _hash_code  # noqa: PLC0415

    raw_code = _generate_otp()
    expires_at = datetime.now(UTC) + timedelta(minutes=10)
    await conn.execute(
        sa.insert(t_login_codes).values(
            email=email,
            code_hash=_hash_code(raw_code),
            expires_at=expires_at,
        )
    )


async def _create_space(conn: AsyncConnection, slug: str = "internal") -> uuid.UUID:
    space_id = uuid.uuid4()
    await conn.execute(sa.insert(t_spaces).values(id=space_id, slug=slug, name="Test Space"))
    return space_id


@pytest.mark.integration
class TestListToolsIntegration:
    async def test_unauthenticated_returns_401(
        self,
        client: AsyncClient,  # type: ignore[name-defined] # noqa: F821
    ) -> None:
        res = await client.get("/api/v1/tools")
        assert res.status_code == 401

    async def test_returns_empty_without_internal_space(
        self,
        client: AsyncClient,  # type: ignore[name-defined] # noqa: F821
        db_conn: AsyncConnection,
    ) -> None:
        from tests.modules.api.test_routes_chat import _login as _do_login  # noqa: PLC0415

        token, _ = await _do_login(client, db_conn, f"tools-{uuid.uuid4()}@test.com")
        res = await client.get("/api/v1/tools", cookies={"session": token})
        assert res.status_code == 200
        assert res.json() == []

    async def test_returns_tool_list_for_internal_space(
        self,
        client: AsyncClient,  # type: ignore[name-defined] # noqa: F821
        db_conn: AsyncConnection,
    ) -> None:
        from tests.modules.api.test_routes_chat import _login as _do_login  # noqa: PLC0415

        space_id = await _create_space(db_conn, slug=f"internal-{uuid.uuid4()}")
        # Insert via raw SQL because the endpoint looks for slug="internal";
        # to avoid colliding with other tests we update the slug after insert.
        await db_conn.execute(
            sa.update(t_spaces).where(t_spaces.c.id == space_id).values(slug="internal")
        )
        tool_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_tools).values(
                id=tool_id,
                space_id=space_id,
                slug="test-tool",
                name="Test Tool",
                summary="Does stuff",
            )
        )
        token, _ = await _do_login(client, db_conn, f"tools2-{uuid.uuid4()}@test.com")
        res = await client.get("/api/v1/tools", cookies={"session": token})
        assert res.status_code == 200
        data = res.json()
        assert any(t["name"] == "Test Tool" for t in data)
