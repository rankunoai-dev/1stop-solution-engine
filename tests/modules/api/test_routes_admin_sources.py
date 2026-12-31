"""Integration tests for the admin tools, sources and sync routes."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.gdrive.client import DriveFile
from src.integrations.gdrive.folder import GOOGLE_FOLDER_MIME
from src.integrations.github.client import Repository
from src.modules.api import routes_admin_sync
from src.modules.ingestion.sync import SYNC_SOURCE_KIND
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

    # Adding a source starts its first sync, and "Sync now" joins that one.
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


async def test_picked_places_are_added_once_and_synced(
    client: AsyncClient, db_conn: AsyncConnection
) -> None:
    _, csrf = await _login_as_admin(client, db_conn)
    client.headers["X-CSRF-Token"] = csrf
    tool_id = (await client.post("/api/v1/admin/tools", json={"name": "Picked"})).json()["id"]
    old = {"tool_id": tool_id, "drive_folder": "1AbC_def-456"}
    assert (await client.post("/api/v1/admin/sources", json=old)).status_code == 201

    body = {
        "tool_id": tool_id,
        "repos": [{"name": "acme/one", "branch": "main"}, {"name": "acme/two", "branch": "dev"}],
        "drive": [
            {"id": "1AbC_def-456", "name": "Docs", "kind": "folder"},
            {"id": "f1", "name": "Plan.docx", "kind": "file"},
        ],
    }
    first = await client.post("/api/v1/admin/sources/bulk", json=body)
    assert (first.status_code, first.json()) == (201, {"added": 3, "already_added": 1})
    second = await client.post("/api/v1/admin/sources/bulk", json=body)
    assert second.json() == {"added": 0, "already_added": 4}

    rows = await db_conn.execute(
        sa.select(t_sources.c.id, t_sources.c.locator).where(
            t_sources.c.tool_id == uuid.UUID(tool_id)
        )
    )
    sources = {str(row.id): row.locator for row in rows}
    assert {"file_id": "f1", "name": "Plan.docx"} in sources.values()
    jobs = await db_conn.execute(
        sa.select(t_jobs.c.payload).where(t_jobs.c.kind == SYNC_SOURCE_KIND)
    )
    assert set(sources) <= {payload["source_id"] for payload in jobs.scalars()}

    for bad in (
        {"tool_id": tool_id},
        {"tool_id": tool_id, "repos": [{"name": "../x", "branch": "main?x=1"}]},
    ):
        assert (await client.post("/api/v1/admin/sources/bulk", json=bad)).status_code == 422


async def test_lists_of_github_and_drive(
    client: AsyncClient, db_conn: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _login_as_admin(client, db_conn)
    settings = MagicMock(github_token=None, gdrive_service_account_json_b64=None)
    monkeypatch.setattr(routes_admin_sync, "get_onestop_settings", lambda: settings)
    for path in ("github/repos", "drive/items"):
        assert (await client.get(f"/api/v1/admin/{path}")).status_code == 409

    settings.github_token = settings.gdrive_service_account_json_b64 = SecretStr("key")
    repos = [Repository(name="acme/one", branch="main", private=True)]
    monkeypatch.setattr(routes_admin_sync, "list_repositories", lambda _token: repos)
    drive = MagicMock()
    drive.return_value.__enter__.return_value.list_all.return_value = [
        DriveFile(id="f1", name="b.md", mime_type="text/markdown", parents=["d2"]),
        DriveFile(id="f3", name="c.md", mime_type="text/markdown", parents=["d1"]),
        DriveFile(id="f2", name="a.png", mime_type="image/png", parents=["not-shared"]),
        DriveFile(id="d2", name="Sub", mime_type=GOOGLE_FOLDER_MIME, parents=["d1"]),
        DriveFile(id="d1", name="Docs", mime_type=GOOGLE_FOLDER_MIME, parents=["hidden"]),
    ]
    monkeypatch.setattr(routes_admin_sync, "GoogleDriveClient", drive)
    assert (await client.get("/api/v1/admin/github/repos")).json() == [
        {"name": "acme/one", "branch": "main", "private": True}
    ]
    items = (await client.get("/api/v1/admin/drive/items")).json()
    # "Docs" is the shared folder, so its content is listed; "b.md" comes with "Sub".
    assert [(i["id"], i["kind"], i["folder"], i["readable"]) for i in items] == [
        ("d2", "folder", "Docs", True),
        ("f2", "file", "", False),
        ("f3", "file", "Docs", True),
    ]

    def refuse(_token: str) -> None:
        raise PermissionError("GitHub rejected GITHUB_TOKEN")

    monkeypatch.setattr(routes_admin_sync, "list_repositories", refuse)
    failed = await client.get("/api/v1/admin/github/repos")
    assert (failed.status_code, failed.json()["detail"]) == (502, "GitHub rejected GITHUB_TOKEN")
