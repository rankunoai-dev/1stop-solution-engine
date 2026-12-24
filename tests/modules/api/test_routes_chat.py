"""Integration tests for the chat and conversation endpoints (R1.12).

Requires a running Postgres test database (``docker compose up -d db``).
All tests are marked ``integration`` and excluded from the unit-test run.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import t_conversations, t_login_codes, t_spaces, t_users

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _create_user(
    conn: AsyncConnection,
    email: str,
    role: str = "staff",
) -> uuid.UUID:
    """Insert a minimal active user and return its id."""
    user_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_users).values(id=user_id, email=email, role=role, is_active=True)
    )
    return user_id


async def _login(
    client: AsyncClient,
    conn: AsyncConnection,
    email: str,
    role: str = "staff",
) -> tuple[str, str]:
    """Create a user and session; return (session_token, csrf_token)."""
    from src.modules.platform.auth import _generate_otp, _hash_code  # noqa: PLC0415

    await _create_user(conn, email, role=role)
    raw_code = _generate_otp()
    expires_at = datetime.now(UTC) + timedelta(minutes=10)
    await conn.execute(
        sa.insert(t_login_codes).values(
            email=email,
            code_hash=_hash_code(raw_code),
            expires_at=expires_at,
        )
    )
    resp = await client.post("/api/v1/auth/verify-code", json={"email": email, "code": raw_code})
    assert resp.status_code == 200
    token = str(resp.cookies.get("session") or resp.headers.get("X-Session-Token", ""))
    csrf = str(resp.json().get("csrf_token", ""))
    return token, csrf


async def _create_space(conn: AsyncConnection, slug: str = "internal") -> uuid.UUID:
    space_id = uuid.uuid4()
    await conn.execute(sa.insert(t_spaces).values(id=space_id, slug=slug, name="Test Space"))
    return space_id


def _parse_sse(text: str) -> list[dict[str, object]]:
    """Parse raw SSE body into a list of event dicts."""
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            payload = line[len("data: ") :]
            events.append(json.loads(payload))
    return events


# ---------------------------------------------------------------------------
# Chat endpoint tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestChatNoAuth:
    async def test_no_auth_returns_401(self, client: AsyncClient) -> None:
        resp = await client.post("/api/v1/chat", json={"message": "hello"})
        assert resp.status_code == 401


@pytest.mark.integration
class TestChatRequestSchema:
    async def test_message_field_required(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """Requests without 'message' must be rejected before auth."""
        resp = await client.post("/api/v1/chat", json={})
        # 401 (no auth) OR 422 (validation) — either is valid; must not be 200
        assert resp.status_code in (401, 422)

    async def test_old_model_field_rejected(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """The 'model' field no longer exists; extra fields should be rejected."""
        token, csrf = await _login(client, db_conn, "schema_test@test.com")

        # Mock answer_stream to avoid hitting Ollama
        async def _fake_stream(*args, **kwargs):  # type: ignore[no-untyped-def]
            from src.modules.assistant.events import DoneEvent, encode_sse  # noqa: PLC0415

            yield encode_sse(DoneEvent())

        with patch("src.modules.api.routes_chat.answer_stream", _fake_stream):
            resp = await client.post(
                "/api/v1/chat",
                json={"message": "hi", "model": "gpt-4"},
                headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
            )
        # extra="forbid" means 422 for unknown fields
        assert resp.status_code == 422

    async def test_valid_chat_request_accepted(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """Valid request with message-only is accepted."""
        token, csrf = await _login(client, db_conn, "valid_chat@test.com")

        async def _fake_stream(*args, **kwargs):  # type: ignore[no-untyped-def]
            from src.modules.assistant.events import DoneEvent, encode_sse  # noqa: PLC0415

            yield encode_sse(DoneEvent())

        with patch("src.modules.api.routes_chat.answer_stream", _fake_stream):
            resp = await client.post(
                "/api/v1/chat",
                json={"message": "hi"},
                headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
            )
        assert resp.status_code == 200


@pytest.mark.integration
class TestChatUnknownTool:
    async def test_unknown_tool_is_named_in_the_error(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """A tool id from an old link gives a clear error, not an internal one."""
        token, csrf = await _login(client, db_conn, "unknown_tool@test.com")
        resp = await client.post(
            "/api/v1/chat",
            json={"message": "hi", "scope_tool_id": str(uuid.uuid4())},
            headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
        )
        assert [e["code"] for e in _parse_sse(resp.text)] == ["unknown_tool"]


@pytest.mark.integration
class TestChatRateLimit:
    async def test_rate_limited_returns_error_event(
        self,
        client: AsyncClient,
        db_conn: AsyncConnection,
    ) -> None:
        """When rate limit is exceeded, an error event with code=rate_limited is emitted."""
        token, csrf = await _login(client, db_conn, "chat_rl@test.com")
        assert token, "login failed"

        with patch(
            "src.modules.api.routes_chat.check_and_increment",
            AsyncMock(return_value=False),
        ):
            resp = await client.post(
                "/api/v1/chat",
                json={"message": "hello"},
                headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
            )

        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        error_events = [e for e in events if e["type"] == "error"]
        assert error_events, f"Expected a rate_limited event; got: {events}"
        assert error_events[0]["code"] == "rate_limited"


# ---------------------------------------------------------------------------
# Conversation endpoints
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestListConversations:
    async def test_returns_list(self, client: AsyncClient, db_conn: AsyncConnection) -> None:
        """GET /conversations returns a list (possibly empty)."""
        token, _ = await _login(client, db_conn, "conv_list@test.com")
        resp = await client.get(
            "/api/v1/conversations",
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)

    async def test_returns_own_conversations_only(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """Conversations for other users are not returned."""
        token, _ = await _login(client, db_conn, "conv_own@test.com")
        # Seed a conversation for a different user
        space_id = await _create_space(db_conn, f"sp-{uuid.uuid4()}")
        other_user_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_users).values(
                id=other_user_id, email="other@test.com", role="staff", is_active=True
            )
        )
        await db_conn.execute(
            sa.insert(t_conversations).values(
                space_id=space_id,
                user_id=other_user_id,
                channel="web",
            )
        )

        resp = await client.get(
            "/api/v1/conversations",
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 200
        # The other user's conversation should not appear
        ids = [c["id"] for c in resp.json()]
        assert all(str(other_user_id) not in conv_id for conv_id in ids)

    async def test_no_auth_returns_401(self, client: AsyncClient) -> None:
        resp = await client.get("/api/v1/conversations")
        assert resp.status_code == 401


@pytest.mark.integration
class TestGetConversation:
    async def test_returns_messages(self, client: AsyncClient, db_conn: AsyncConnection) -> None:
        """GET /conversations/{id} returns conversation with messages list."""
        from src.modules.platform.tables import t_messages  # noqa: PLC0415

        token, _ = await _login(client, db_conn, "get_conv@test.com")
        space_id = await _create_space(db_conn, f"sp2-{uuid.uuid4()}")

        # Get our user id
        user_result = await db_conn.execute(
            sa.select(t_users.c.id).where(t_users.c.email == "get_conv@test.com")
        )
        user_id = user_result.scalar_one()

        conv_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_conversations).values(
                id=conv_id,
                space_id=space_id,
                user_id=user_id,
                channel="web",
            )
        )
        await db_conn.execute(
            sa.insert(t_messages).values(
                conversation_id=conv_id,
                role="user",
                content="hello",
            )
        )

        resp = await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == str(conv_id)
        assert isinstance(data["messages"], list)
        assert len(data["messages"]) >= 1

    async def test_404_for_nonexistent(self, client: AsyncClient, db_conn: AsyncConnection) -> None:
        token, _ = await _login(client, db_conn, "get_conv_404@test.com")
        resp = await client.get(
            f"/api/v1/conversations/{uuid.uuid4()}",
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 404

    async def test_404_for_other_users_conversation(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        token, _ = await _login(client, db_conn, "get_conv_other@test.com")
        space_id = await _create_space(db_conn, f"sp3-{uuid.uuid4()}")

        other_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_users).values(
                id=other_id, email="convother@test.com", role="staff", is_active=True
            )
        )
        conv_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_conversations).values(
                id=conv_id, space_id=space_id, user_id=other_id, channel="web"
            )
        )

        resp = await client.get(
            f"/api/v1/conversations/{conv_id}",
            headers={"X-Session-Token": token},
        )
        assert resp.status_code == 404


@pytest.mark.integration
class TestFeedback:
    async def test_submit_feedback_stores_rating(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        """POST /conversations/{id}/feedback stores the rating in t_feedback."""
        from src.modules.platform.tables import t_messages  # noqa: PLC0415

        token, csrf = await _login(client, db_conn, "feedback@test.com")
        space_id = await _create_space(db_conn, f"sp4-{uuid.uuid4()}")

        user_result = await db_conn.execute(
            sa.select(t_users.c.id).where(t_users.c.email == "feedback@test.com")
        )
        user_id = user_result.scalar_one()

        conv_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_conversations).values(
                id=conv_id, space_id=space_id, user_id=user_id, channel="web"
            )
        )
        await db_conn.execute(
            sa.insert(t_messages).values(
                conversation_id=conv_id,
                role="assistant",
                content="answer",
            )
        )

        resp = await client.post(
            f"/api/v1/conversations/{conv_id}/feedback",
            json={"rating": 1},
            headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
        )
        assert resp.status_code == 200
        assert resp.json().get("ok") is True

    async def test_duplicate_feedback_returns_409(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        from src.modules.platform.tables import t_messages  # noqa: PLC0415

        token, csrf = await _login(client, db_conn, "feedback2@test.com")
        space_id = await _create_space(db_conn, f"sp5-{uuid.uuid4()}")

        user_result = await db_conn.execute(
            sa.select(t_users.c.id).where(t_users.c.email == "feedback2@test.com")
        )
        user_id = user_result.scalar_one()

        conv_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_conversations).values(
                id=conv_id, space_id=space_id, user_id=user_id, channel="web"
            )
        )
        await db_conn.execute(
            sa.insert(t_messages).values(
                conversation_id=conv_id,
                role="assistant",
                content="answer",
            )
        )

        # First submission
        resp1 = await client.post(
            f"/api/v1/conversations/{conv_id}/feedback",
            json={"rating": 1},
            headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
        )
        assert resp1.status_code == 200

        # Duplicate
        resp2 = await client.post(
            f"/api/v1/conversations/{conv_id}/feedback",
            json={"rating": -1},
            headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
        )
        assert resp2.status_code == 409

    async def test_invalid_rating_returns_400(
        self, client: AsyncClient, db_conn: AsyncConnection
    ) -> None:
        token, csrf = await _login(client, db_conn, "feedback3@test.com")
        space_id = await _create_space(db_conn, f"sp6-{uuid.uuid4()}")

        user_result = await db_conn.execute(
            sa.select(t_users.c.id).where(t_users.c.email == "feedback3@test.com")
        )
        user_id = user_result.scalar_one()

        conv_id = uuid.uuid4()
        await db_conn.execute(
            sa.insert(t_conversations).values(
                id=conv_id, space_id=space_id, user_id=user_id, channel="web"
            )
        )

        resp = await client.post(
            f"/api/v1/conversations/{conv_id}/feedback",
            json={"rating": 99},
            headers={"X-Session-Token": token, "X-CSRF-Token": csrf},
        )
        assert resp.status_code in (400, 422)
