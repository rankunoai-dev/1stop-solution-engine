"""Unit tests for the editable spend caps."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from src.modules.api.app import create_app
from src.modules.api.deps import current_user, get_db_conn, require_admin, verify_csrf
from src.modules.platform.auth import UserRow


def _admin_client(conn: AsyncMock) -> TestClient:
    admin = UserRow(
        id=uuid.uuid4(),
        email="admin@rankuno.com",
        display_name="Admin",
        role="admin",
        is_active=True,
    )
    app = create_app()
    app.dependency_overrides[current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[verify_csrf] = lambda: None
    app.dependency_overrides[get_db_conn] = lambda: conn
    return TestClient(app)


class TestAdminSpendCaps:
    def test_update_spend_caps_rejects_day_gt_month(self) -> None:
        client = _admin_client(AsyncMock())
        resp = client.put(
            "/api/v1/admin/spend/caps",
            json={"day_cap_usd": 20.0, "month_cap_usd": 10.0},
        )
        assert resp.status_code == 422

    def test_update_spend_caps_persists_and_audits(self) -> None:
        conn = AsyncMock()
        client = _admin_client(conn)
        resp = client.put(
            "/api/v1/admin/spend/caps",
            json={"day_cap_usd": 5.0, "month_cap_usd": 50.0},
        )
        assert resp.status_code == 200
        assert resp.json() == {"day_cap_usd": 5.0, "month_cap_usd": 50.0}
        assert conn.execute.await_count == 2
