"""Unit tests for backend security and auth hardening fixes (no DB required)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.core.config import Environment
from src.modules.api.app import create_app
from src.modules.api.deps import current_user, get_db_conn, require_admin, verify_csrf
from src.modules.api.routes_admin_audit import _escape_like_prefix
from src.modules.platform.auth import UserRow, VerifyResult


def _make_user(role: str = "admin") -> UserRow:
    return UserRow(
        id=uuid.uuid4(),
        email=f"{role}@rankuno.com",
        display_name=role.title(),
        role=role,
        is_active=True,
    )


def _client_with_user(user: UserRow, *, override_csrf: bool = False) -> TestClient:
    app = create_app()
    mock_conn = AsyncMock()
    mock_conn.execute.return_value = MagicMock(
        mappings=MagicMock(return_value=MagicMock(fetchall=MagicMock(return_value=[]))),
        scalar_one=MagicMock(return_value=1),
        scalar_one_or_none=MagicMock(return_value=None),
    )
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[get_db_conn] = lambda: mock_conn
    if override_csrf:
        app.dependency_overrides[verify_csrf] = lambda: None
    return TestClient(app)


class TestChatAndFeedbackSecurity:
    def test_chat_requires_csrf(self) -> None:
        user = _make_user("staff")
        client = _client_with_user(user)
        # The chat route may call current_user directly instead of depending on it.
        with patch("src.modules.api.deps.current_user", AsyncMock(return_value=user)):
            resp = client.post(
                "/api/v1/chat",
                json={"message": "hello"},
                headers={"X-Session-Token": "tok"},
            )
        assert resp.status_code == 403

    def test_feedback_requires_csrf(self) -> None:
        client = _client_with_user(_make_user("staff"))
        resp = client.post(
            f"/api/v1/conversations/{uuid.uuid4()}/feedback",
            json={"rating": 1},
            headers={"X-Session-Token": "tok"},
        )
        assert resp.status_code == 403

    def test_feedback_rejects_oversized_reason(self) -> None:
        client = _client_with_user(_make_user("staff"), override_csrf=True)
        resp = client.post(
            f"/api/v1/conversations/{uuid.uuid4()}/feedback",
            json={"rating": 1, "reason": "x" * 2001},
        )
        assert resp.status_code == 422


class TestAuthSecurity:
    def test_request_code_skips_otp_when_rate_limited(self) -> None:
        app = create_app()
        app.dependency_overrides[get_db_conn] = lambda: AsyncMock()
        client = TestClient(app)

        with (
            patch("src.modules.api.routes_auth.check_and_increment", AsyncMock(return_value=False)),
            patch("src.modules.api.routes_auth.request_login_code", AsyncMock()) as mock_req,
        ):
            resp = client.post(
                "/api/v1/auth/request-code",
                json={"email": "  USER@RankUno.com  "},
            )

        assert resp.status_code == 200
        mock_req.assert_not_awaited()

    def test_request_code_strips_and_lowercases_email(self) -> None:
        app = create_app()
        app.dependency_overrides[get_db_conn] = lambda: AsyncMock()
        client = TestClient(app)

        with (
            patch("src.modules.api.routes_auth.check_and_increment", AsyncMock(return_value=True)),
            patch("src.modules.api.routes_auth.request_login_code", AsyncMock()) as mock_req,
        ):
            resp = client.post(
                "/api/v1/auth/request-code",
                json={"email": "  User@RankUno.com  "},
            )

        assert resp.status_code == 200
        mock_req.assert_awaited_once()
        assert mock_req.call_args.args[1] == "user@rankuno.com"

    def test_verify_code_sets_secure_cookie_in_production(self) -> None:
        app = create_app()
        app.dependency_overrides[get_db_conn] = lambda: AsyncMock()
        client = TestClient(app)

        prod_settings = MagicMock()
        prod_settings.environment = Environment.PRODUCTION
        prod_settings.session_secret = SecretStr("s" * 40)
        prod_settings.trusted_proxy_hops = 0
        user = _make_user("staff")

        with (
            patch("src.modules.api.routes_auth.check_and_increment", AsyncMock(return_value=True)),
            patch(
                "src.modules.api.routes_auth.verify_login_code",
                AsyncMock(return_value=(VerifyResult.OK, user)),
            ),
            patch(
                "src.modules.api.routes_auth.create_session",
                AsyncMock(return_value=("raw-session-token", uuid.uuid4())),
            ),
            patch("src.modules.api.routes_auth.get_onestop_settings", return_value=prod_settings),
        ):
            resp = client.post(
                "/api/v1/auth/verify-code",
                json={"email": "staff@rankuno.com", "code": "123456"},
            )

        assert resp.status_code == 200
        set_cookie = resp.headers["set-cookie"].lower()
        assert "httponly" in set_cookie
        assert "secure" in set_cookie

    def test_cors_never_uses_wildcard_with_credentials(self) -> None:
        dev_app = create_app()
        cors_mw = [m for m in dev_app.user_middleware if "CORS" in str(m.cls)]
        assert cors_mw
        assert "*" not in cors_mw[0].kwargs["allow_origins"]

        prod_settings = MagicMock()
        prod_settings.environment = Environment.PRODUCTION
        prod_settings.app_url = None
        with patch("src.modules.api.app.get_onestop_settings", return_value=prod_settings):
            prod_app = create_app()
        prod_cors = [m for m in prod_app.user_middleware if "CORS" in str(m.cls)]
        assert prod_cors
        assert prod_cors[0].kwargs["allow_origins"] == []


class TestAdminSecurityAndValidation:
    def test_admin_cannot_demote_self(self) -> None:
        admin = _make_user("admin")
        app = create_app()
        conn = AsyncMock()
        target_result = MagicMock()
        target_result.mappings.return_value.fetchone.return_value = {
            "id": admin.id,
            "role": "admin",
            "is_active": True,
        }
        conn.execute.return_value = target_result

        app.dependency_overrides[current_user] = lambda: admin
        app.dependency_overrides[require_admin] = lambda: admin
        app.dependency_overrides[verify_csrf] = lambda: None
        app.dependency_overrides[get_db_conn] = lambda: conn

        client = TestClient(app)
        resp = client.patch(
            f"/api/v1/admin/users/{admin.id}",
            json={"role": "STAFF"},
        )
        assert resp.status_code == 422
        assert "demote" in resp.json()["detail"].lower()

    def test_admin_list_endpoints_reject_non_positive_limit(self) -> None:
        client = _client_with_user(_make_user("admin"))
        assert client.get("/api/v1/admin/jobs?limit=-1").status_code == 422
        assert client.get("/api/v1/admin/quarantine?limit=0").status_code == 422
        assert client.get("/api/v1/admin/audit?limit=-5").status_code == 422

    def test_audit_rejects_invalid_actor_uuid(self) -> None:
        client = _client_with_user(_make_user("admin"))
        resp = client.get("/api/v1/admin/audit?actor_user_id=not-a-uuid")
        assert resp.status_code == 422

    def test_audit_escapes_like_wildcards(self) -> None:
        assert _escape_like_prefix("foo%_bar\\baz") == "foo\\%\\_bar\\\\baz"

    def test_quarantine_rejects_oversized_note(self) -> None:
        client = _client_with_user(_make_user("admin"), override_csrf=True)
        resp = client.post(
            f"/api/v1/admin/quarantine/{uuid.uuid4()}/resolve",
            json={"note": "a" * 1001},
        )
        assert resp.status_code == 422
