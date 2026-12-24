"""Login protection checked against a real Postgres.

Rows are committed here, because the point of these tests is what survives
after a request ends.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request

from src.modules.api import routes_auth
from src.modules.platform.auth import _hash_code
from src.modules.platform.settings import OneStopSettings
from src.modules.platform.tables import t_jobs, t_login_codes, t_users

_CODE = "123456"


def _request(forwarded: str | None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "headers": headers, "client": ("10.0.0.1", 1)})


@pytest.mark.parametrize(
    ("hops", "forwarded", "expected"),
    [
        (0, "203.0.113.9", "10.0.0.1"),
        (1, "203.0.113.9", "203.0.113.9"),
        (1, "1.1.1.1, 203.0.113.9", "203.0.113.9"),  # first entry was typed by the caller
        (2, "203.0.113.9", "10.0.0.1"),
        (1, None, "10.0.0.1"),
    ],
)
def test_client_ip(
    monkeypatch: pytest.MonkeyPatch, hops: int, forwarded: str | None, expected: str
) -> None:
    settings = OneStopSettings(_env_file=None, trusted_proxy_hops=hops)
    monkeypatch.setattr(routes_auth, "get_onestop_settings", lambda: settings)
    assert routes_auth._client_ip(_request(forwarded)) == expected  # noqa: SLF001


def _use_settings(monkeypatch: pytest.MonkeyPatch, **values: object) -> None:
    settings = OneStopSettings(_env_file=None, session_secret=SecretStr("s" * 40), **values)
    for module in (
        "src.modules.api.routes_auth",
        "src.modules.api.deps",
        "src.modules.platform.auth",
    ):
        monkeypatch.setattr(f"{module}.get_onestop_settings", lambda: settings)


async def _add_user_with_code(engine: AsyncEngine, role: str = "staff") -> tuple[uuid.UUID, str]:
    email = f"{uuid.uuid4().hex}@test.com"
    async with engine.begin() as conn:
        user_id = (
            await conn.execute(
                sa.insert(t_users)
                .values(email=email, role=role, is_active=True)
                .returning(t_users.c.id)
            )
        ).scalar_one()
        await conn.execute(
            sa.insert(t_login_codes).values(
                email=email,
                code_hash=_hash_code(_CODE),
                expires_at=datetime.now(UTC) + timedelta(minutes=10),
            )
        )
    return user_id, email


@pytest.mark.integration
class TestLoginProtection:
    async def test_right_code_is_refused_after_five_wrong_ones(
        self, client: AsyncClient, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _use_settings(monkeypatch)
        _, email = await _add_user_with_code(test_engine)
        for _ in range(5):
            resp = await client.post(
                "/api/v1/auth/verify-code", json={"email": email, "code": "000000"}
            )
            assert resp.status_code == 422
        resp = await client.post("/api/v1/auth/verify-code", json={"email": email, "code": _CODE})
        assert resp.status_code == 422
        async with test_engine.connect() as conn:
            attempts = await conn.execute(
                sa.select(t_login_codes.c.attempts).where(t_login_codes.c.email == email)
            )
            assert attempts.scalar_one() == 5

    async def test_allowed_email_gets_an_account_and_others_do_not(
        self, client: AsyncClient, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        allowed, other = (f"{uuid.uuid4().hex}@test.com" for _ in range(2))
        _use_settings(monkeypatch, allowed_emails=[allowed])
        bodies = []
        for email in (allowed, other):
            resp = await client.post("/api/v1/auth/request-code", json={"email": email})
            assert resp.status_code == 200
            bodies.append(resp.json())
        assert bodies[0] == bodies[1]
        async with test_engine.connect() as conn:
            rows = await conn.execute(
                sa.select(t_users.c.email, t_users.c.role).where(
                    t_users.c.email.in_([allowed, other])
                )
            )
            assert [tuple(r) for r in rows.fetchall()] == [(allowed, "staff")]

    async def test_admin_actions_are_audited_and_filterable(
        self, client: AsyncClient, test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _use_settings(monkeypatch)
        admin_id, email = await _add_user_with_code(test_engine, role="admin")
        resp = await client.post("/api/v1/auth/verify-code", json={"email": email, "code": _CODE})
        assert resp.status_code == 200
        client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]

        created = await client.post(
            "/api/v1/admin/users", json={"email": f"{uuid.uuid4().hex}@test.com", "role": "staff"}
        )
        assert created.status_code in (200, 201), created.text
        changed = await client.patch(
            f"/api/v1/admin/users/{created.json()['id']}", json={"is_active": False}
        )
        assert changed.status_code == 200, changed.text
        for enabled in (True, False):
            resp = await client.post("/api/v1/admin/spend/kill-switch", json={"enabled": enabled})
            assert resp.status_code == 200, resp.text

        audit = await client.get("/api/v1/admin/audit", params={"actor_user_id": str(admin_id)})
        assert audit.status_code == 200, audit.text
        assert {row["action"] for row in audit.json()} == {
            "login.succeeded",
            "user.created",
            "user.updated",
            "spend.kill_switch",
        }
        only_user = await client.get(
            "/api/v1/admin/audit", params={"actor_user_id": str(admin_id), "action": "user."}
        )
        assert len(only_user.json()) == 2
        for params in ({}, {"status": "queued"}):
            assert (await client.get("/api/v1/admin/jobs", params=params)).status_code == 200


@pytest.mark.integration
async def test_housekeeping_removes_old_login_codes(
    test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.modules.assistant import housekeeping
    from src.modules.platform.jobs import ClaimedJob

    async with test_engine.begin() as conn:
        job_id = (
            await conn.execute(
                sa.insert(t_jobs)
                .values(
                    kind="send_login_email",
                    payload={"email": "a@test.com", "code": _CODE},
                    status="succeeded",
                    created_at=datetime.now(UTC) - timedelta(hours=2),
                )
                .returning(t_jobs.c.id)
            )
        ).scalar_one()
    monkeypatch.setattr(housekeeping, "transaction", test_engine.begin)
    await housekeeping._handle_housekeeping(  # noqa: SLF001
        ClaimedJob(id=uuid.uuid4(), kind="housekeeping", payload={}, attempts=1, max_attempts=3)
    )
    async with test_engine.connect() as conn:
        payload = await conn.execute(sa.select(t_jobs.c.payload).where(t_jobs.c.id == job_id))
        assert payload.scalar_one() == {"email": "a@test.com"}
