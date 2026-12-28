"""Integration tests for the admin tools, sources and sync routes."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import t_audit_log, t_jobs, t_sources
from tests.modules.api.test_routes_admin_jobs import _login_as_admin

pytestmark = pytest.mark.integration


async def test_add_tool_add_source_and_sync(client: AsyncClient, db_conn: AsyncConnection) -> None:
    _, csrf = await _login_as_admin(client, db_conn)
    client.headers["X-CSRF-Token"] = csrf

    created = await client.post("/api/v1/admin/tools", json={"name": " Audit Bot "})
    assert created.status_code == 201
    tool = created.json()
    assert (tool["name"], tool["slug"]) == ("Audit Bot", "audit-bot")
    again = await client.post("/api/v1/admin/tools", json={"name": "Audit bot"})
    assert again.status_code == 409

    body = {"tool_id": tool["id"], "repo": "https://github.com/acme/bot.git"}
    added = await client.post("/api/v1/admin/sources", json=body)
    assert added.status_code == 201
    source = added.json()
    assert source["locator"] == {"repo": "acme/bot", "branch": "main"}
    assert (await client.post("/api/v1/admin/sources", json=body)).status_code == 409

    listed = (await client.get("/api/v1/admin/sync")).json()
    assert [s["tool_name"] for s in listed if s["id"] == source["id"]] == ["Audit Bot"]

    synced = await client.post(f"/api/v1/admin/sync/{source['id']}", json={})
    assert synced.status_code == 200
    payload = await db_conn.execute(
        sa.select(t_jobs.c.payload).where(t_jobs.c.id == uuid.UUID(synced.json()["job_ids"][0]))
    )
    assert payload.scalar_one() == {"source_id": source["id"]}
    actions = await db_conn.execute(sa.select(t_audit_log.c.action))
    assert {"tool.created", "source.created", "sync.requested"} <= set(actions.scalars())


async def test_bad_requests_are_refused(client: AsyncClient, db_conn: AsyncConnection) -> None:
    _, csrf = await _login_as_admin(client, db_conn)
    no_csrf = await client.post("/api/v1/admin/tools", json={"name": "X"})
    assert no_csrf.status_code == 403
    client.headers["X-CSRF-Token"] = csrf

    tool_id = (await client.post("/api/v1/admin/tools", json={"name": "X"})).json()["id"]
    for path, body, status in [
        ("tools", {"name": "   "}, 422),
        ("sources", {"tool_id": tool_id, "repo": "https://gitlab.com/a/b"}, 422),
        ("sources", {"tool_id": tool_id, "repo": "a/b", "branch": "x?y=1"}, 422),
        ("sources", {"tool_id": str(uuid.uuid4()), "repo": "a/b"}, 404),
        ("sources", {"tool_id": tool_id}, 422),
        ("sources", {"tool_id": tool_id, "repo": "a/b", "drive_folder": "1AbC_def-456"}, 422),
        ("sources", {"tool_id": tool_id, "drive_folder": "https://example.com/x"}, 422),
        (f"sync/{uuid.uuid4()}", {}, 404),
    ]:
        resp = await client.post(f"/api/v1/admin/{path}", json=body)
        assert resp.status_code == status, (path, body, resp.text)


async def test_csv_import_and_drive_that_is_not_set_up(
    client: AsyncClient, db_conn: AsyncConnection
) -> None:
    _, csrf = await _login_as_admin(client, db_conn)
    client.headers["X-CSRF-Token"] = csrf

    resp = await client.post(
        "/api/v1/admin/tools/import",
        json={"csv": "Tool Name,GitHub URL\nImported One,acme/one\n,acme/two\n"},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "tools": 1,
        "syncs_started": 1,
        "issues": ["Row 3: missing tool name; skipped."],
    }
    registry = await db_conn.execute(
        sa.select(t_sources.c.id).where(t_sources.c.kind == "drive_registry")
    )
    sync = await client.post(f"/api/v1/admin/sync/{registry.scalar_one()}", json={})
    assert sync.status_code == 409
    assert "Google Drive" in sync.json()["detail"]


async def test_add_a_drive_folder_and_sync_it(
    client: AsyncClient, db_conn: AsyncConnection
) -> None:
    _, csrf = await _login_as_admin(client, db_conn)
    client.headers["X-CSRF-Token"] = csrf
    tool_id = (await client.post("/api/v1/admin/tools", json={"name": "Drive Tool"})).json()["id"]
    body = {
        "tool_id": tool_id,
        "drive_folder": "https://drive.google.com/drive/folders/1AbC_def-456?usp=sharing",
    }

    added = await client.post("/api/v1/admin/sources", json=body)
    assert added.status_code == 201
    assert (added.json()["kind"], added.json()["locator"]) == (
        "drive_file",
        {"folder_id": "1AbC_def-456"},
    )
    assert (await client.post("/api/v1/admin/sources", json=body)).status_code == 409
    synced = await client.post(f"/api/v1/admin/sync/{added.json()['id']}", json={})
    assert synced.json()["enqueued"] == 1
