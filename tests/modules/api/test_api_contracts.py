"""Unit tests for backend API contract fixes (no DB required)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.modules.api.app import create_app
from src.modules.api.deps import current_user, get_db_conn, require_admin, verify_csrf
from src.modules.platform.auth import UserRow, generate_csrf_token


def _make_user(role: str = "admin") -> UserRow:
    return UserRow(
        id=uuid.uuid4(),
        email=f"{role}@rankuno.com",
        display_name=role.title(),
        role=role,
        is_active=True,
    )


def _user_stats_row(user_id: uuid.UUID, email: str, role: str = "staff") -> dict[str, object]:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    return {
        "id": user_id,
        "email": email,
        "display_name": "New User",
        "role": role,
        "is_active": True,
        "created_at": now,
        "last_login_at": None,
        "active_sessions": 0,
        "llm_call_count": 0,
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cost_usd": 0.0,
        "last_llm_call_at": None,
    }


class TestMeReturnsCsrfToken:
    def test_me_includes_session_bound_csrf_token(self) -> None:
        user = _make_user("staff")
        raw_session = "session-token-123"
        secret = "s" * 40
        app = create_app()
        app.dependency_overrides[current_user] = lambda: user

        mock_settings = MagicMock()
        mock_settings.session_secret = SecretStr(secret)

        with patch("src.modules.api.routes_auth.get_onestop_settings", return_value=mock_settings):
            client = TestClient(app)
            resp = client.get("/api/v1/me", headers={"X-Session-Token": raw_session})

        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == user.email
        assert body["csrf_token"] == generate_csrf_token(raw_session, secret)


@pytest.fixture
def _no_audit() -> Iterator[None]:
    """Skip audit entries, so the mocked results match with and without them."""
    with patch("src.modules.api.routes_admin_users.audit_record", AsyncMock(), create=True):
        yield


@pytest.mark.usefixtures("_no_audit")
class TestAdminUsersReturnFullStats:
    def test_create_user_returns_stats_fields(self) -> None:
        admin = _make_user("admin")
        app = create_app()
        conn = AsyncMock()
        dup_res = MagicMock()
        dup_res.fetchone.return_value = None
        ins_res = MagicMock()
        stats_res = MagicMock()
        stats_res.mappings.return_value.one.return_value = _user_stats_row(
            uuid.uuid4(), "new@rankuno.com"
        )
        conn.execute.side_effect = [dup_res, ins_res, stats_res]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.post("/api/v1/admin/users", json={"email": "new@rankuno.com"})
        assert resp.status_code == 201
        data = resp.json()
        for field in (
            "active_sessions",
            "llm_call_count",
            "total_input_tokens",
            "total_output_tokens",
            "total_cost_usd",
            "last_llm_call_at",
        ):
            assert field in data

    def test_patch_user_returns_stats_fields(self) -> None:
        admin = _make_user("admin")
        target_id = uuid.uuid4()
        app = create_app()
        conn = AsyncMock()
        sel_res = MagicMock()
        sel_res.mappings.return_value.fetchone.return_value = {
            "id": target_id,
            "role": "staff",
            "is_active": True,
        }
        upd_res = MagicMock()
        stats_res = MagicMock()
        stats_res.mappings.return_value.one.return_value = _user_stats_row(
            target_id, "target@rankuno.com", role="admin"
        )
        conn.execute.side_effect = [sel_res, upd_res, stats_res]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.patch(f"/api/v1/admin/users/{target_id}", json={"role": "admin"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["role"] == "admin"
        assert data["total_cost_usd"] == 0.0
        assert data["llm_call_count"] == 0


class TestAdminSyncSerialization:
    def test_list_sync_status_serializes_datetime_to_iso(self) -> None:
        admin = _make_user("admin")
        app = create_app()
        conn = AsyncMock()
        row = MagicMock()
        synced_at = datetime(2026, 12, 23, 10, 30, tzinfo=UTC)
        row._mapping = {
            "id": uuid.uuid4(),
            "tool_id": None,
            "tool_name": None,
            "kind": "github_repo",
            "locator": None,
            "status": "active",
            "status_detail": None,
            "last_revision": "abc123",
            "last_synced_at": synced_at,
            "has_index_document": False,
        }
        conn.execute.return_value = [row]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.get("/api/v1/admin/sync")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["last_synced_at"] == synced_at.isoformat()
        assert data[0]["locator"] == {}


class TestHealthAndUnknownApiRoutes:
    def test_both_health_endpoints_return_json_ok(self) -> None:
        client = TestClient(create_app())
        for path in ("/health", "/api/health"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert resp.json() == {"status": "ok"}

    def test_unknown_api_path_returns_404_json(self) -> None:
        client = TestClient(create_app())
        resp = client.get("/api/v1/does-not-exist")
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("application/json")
        # "Not Found" without a built web/dist, "Not found" from the SPA fallback with one.
        assert resp.json()["detail"].lower() == "not found"


class TestReviseCard:
    @pytest.mark.parametrize(("changed", "status_code"), [(1, 200), (0, 422)])
    def test_revise(self, changed: int, status_code: int) -> None:
        admin = _make_user("admin")
        conn = AsyncMock()
        tool_res = MagicMock()
        tool_res.mappings.return_value.fetchone.return_value = {"id": admin.id, "slug": "tool"}
        conn.execute.side_effect = [tool_res, MagicMock(rowcount=changed)]
        app = create_app()
        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn
        resp = TestClient(app).post(f"/api/v1/admin/cards/{admin.id}/revise")
        assert resp.status_code == status_code


class TestCatalogStateGuards:
    def test_update_card_rejects_non_draft_state(self) -> None:
        admin = _make_user("admin")
        tool_id = uuid.uuid4()
        app = create_app()
        conn = AsyncMock()
        tool_res = MagicMock()
        tool_res.mappings.return_value.fetchone.return_value = {"id": tool_id, "slug": "tool"}
        ensure_res = MagicMock()
        card_res = MagicMock()
        card_res.mappings.return_value.fetchone.return_value = {
            "tool_id": tool_id,
            "state": "published",
            "card": {},
            "evidence": {},
            "drafted_model": None,
            "version": 1,
        }
        conn.execute.side_effect = [tool_res, ensure_res, card_res]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.put(
            f"/api/v1/admin/cards/{tool_id}",
            json={"card": {}, "evidence": {}},
        )
        assert resp.status_code == 422
        assert "published" in resp.json()["detail"]

    def test_submit_card_rejects_non_draft_state(self) -> None:
        admin = _make_user("admin")
        tool_id = uuid.uuid4()
        app = create_app()
        conn = AsyncMock()
        tool_res = MagicMock()
        tool_res.mappings.return_value.fetchone.return_value = {"id": tool_id, "slug": "tool"}
        card_res = MagicMock()
        card_res.mappings.return_value.fetchone.return_value = {
            "tool_id": tool_id,
            "state": "in_review",
            "card": {},
            "evidence": {},
            "drafted_model": None,
            "version": 1,
        }
        conn.execute.side_effect = [tool_res, card_res]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.post(f"/api/v1/admin/cards/{tool_id}/submit")
        assert resp.status_code == 422
        assert "in_review" in resp.json()["detail"]

    def test_submit_card_returns_404_when_missing(self) -> None:
        admin = _make_user("admin")
        tool_id = uuid.uuid4()
        app = create_app()
        conn = AsyncMock()
        tool_res = MagicMock()
        tool_res.mappings.return_value.fetchone.return_value = {"id": tool_id, "slug": "tool"}
        card_res = MagicMock()
        card_res.mappings.return_value.fetchone.return_value = None
        conn.execute.side_effect = [tool_res, card_res]

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.post(f"/api/v1/admin/cards/{tool_id}/submit")
        assert resp.status_code == 404
