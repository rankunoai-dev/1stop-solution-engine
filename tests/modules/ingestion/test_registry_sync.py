"""Unit tests for the Google Drive registry parser and sync handler."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import openpyxl
import pytest
import sqlalchemy as sa
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import ConfigurationError, IntegrationError
from src.integrations.gdrive.client import XLSX_MIME, DriveFile
from src.integrations.gdrive.registry import parse_registry_csv, slugify_tool_name, xlsx_to_csv
from src.modules.api.routes_admin_sync import _add_source
from src.modules.ingestion.registry_sync import (
    REGISTRY_SYNC_KIND,
    _handle_registry_sync,
    enqueue_registry_sync,
    register_handlers,
    sync_registry_csv,
)
from src.modules.platform import jobs
from src.modules.platform.tables import t_jobs, t_sources, t_spaces, t_tools, t_users

_MODULE = "src.modules.ingestion.registry_sync"


@asynccontextmanager
async def _fake_transaction() -> AsyncGenerator[AsyncMock, None]:
    yield AsyncMock()


def _settings(key: str | None) -> MagicMock:
    return MagicMock(
        gdrive_service_account_json_b64=SecretStr(key) if key else None,
        gdrive_registry_folder_id="folder",
        gdrive_registry_file_name="Tools.xlsx",
    )


def _workbook(*rows: list[object]) -> bytes:
    book = openpyxl.Workbook()
    for row in rows:
        book.worksheets[0].append(row)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


class TestParseRegistryCsv:
    def test_slugify_tool_name(self) -> None:
        assert slugify_tool_name("RankUno SEO Tool!") == "rankuno-seo-tool"
        assert slugify_tool_name("   ") == "unnamed-tool"

    def test_parses_valid_rows_and_reports_issues(self) -> None:
        csv_text = (
            "name,slug,summary,repo,branch,is_stable,author_email\n"
            "Alpha Tool,,First tool,org/alpha,main,yes,Alice@RankUno.com\n"
            ",missing-name,No name,org/x,main,no,\n"
            "Alpha Tool,alpha-tool,Duplicate,org/dup,main,no,\n"
            "Beta Tool,beta,Second tool,org/beta,dev,false,bob@rankuno.com\n"
        )
        parsed = parse_registry_csv(csv_text)
        assert len(parsed.rows) == 2
        assert parsed.rows[0].slug == "alpha-tool"
        assert parsed.rows[0].is_stable is True
        assert parsed.rows[0].author_email == "alice@rankuno.com"
        assert parsed.rows[1].slug == "beta"
        assert parsed.rows[1].branch == "dev"
        assert len(parsed.issues) == 2
        assert "missing tool name" in parsed.issues[0]
        assert "duplicate slug" in parsed.issues[1]

    @pytest.mark.parametrize(
        ("cell", "repo"),
        [
            ("org/tool", "org/tool"),
            ("https://github.com/org/tool", "org/tool"),
            ("https://github.com/org/tool.git", "org/tool"),
            ("https://github.com/org/tool/tree/dev/docs", "org/tool"),
            ("git@github.com:org/tool.git", "org/tool"),
            ("https://gitlab.com/org/tool", None),
            ("tool", None),
        ],
    )
    def test_repo_cell_formats(self, cell: str, repo: str | None) -> None:
        parsed = parse_registry_csv(f"name,repo\nA,{cell}\n")
        assert parsed.rows[0].repo == repo
        assert len(parsed.issues) == (repo is None)

    @pytest.mark.parametrize(
        ("cell", "status", "issues"),
        [
            ("Live", "active", 0),
            ("In Development", "in_development", 0),
            ("", None, 0),
            ("?", None, 1),
        ],
    )
    def test_status_cell_formats(self, cell: str, status: str | None, issues: int) -> None:
        parsed = parse_registry_csv(f"name,status\nA,{cell}\n")
        assert parsed.rows[0].status == status
        assert len(parsed.issues) == issues

    def test_empty_csv_returns_empty_result(self) -> None:
        parsed = parse_registry_csv("   \n")
        assert parsed.rows == []
        assert parsed.issues == []

    def test_excel_file_with_everyday_column_names(self) -> None:
        data = _workbook(
            ["Tool ID", "Tool Name", "Owner Email", "Problem Statement", "GitHub URL"],
            [7, "Pulse, the checker", "P@example.com", "Checks prompts", "https://github.com/a/p"],
            [None, None, None, None, None],
        )
        (row,) = parse_registry_csv(xlsx_to_csv(data)).rows
        assert (row.row_key, row.slug, row.name) == ("7", "pulse-the-checker", "Pulse, the checker")
        assert (row.author_email, row.summary) == ("p@example.com", "Checks prompts")
        assert row.repo == "a/p"

    def test_a_file_that_is_not_excel_is_refused(self) -> None:
        with pytest.raises(IntegrationError, match="readable Excel"):
            xlsx_to_csv(b"not a workbook")


class TestRegistrySync:
    def test_register_handlers(self) -> None:
        jobs.clear_handlers()
        register_handlers()
        assert REGISTRY_SYNC_KIND in jobs._HANDLERS
        jobs.clear_handlers()

    async def test_sync_registry_csv_upserts_tool_source_and_snapshot(self) -> None:
        tool_id = uuid.uuid4()
        upsert_res = MagicMock()
        upsert_res.scalar_one.return_value = tool_id
        existing_src_res = MagicMock()
        existing_src_res.mappings.return_value.fetchone.return_value = None
        insert_src_res = MagicMock()
        snapshot_res = MagicMock()

        conn = AsyncMock()
        conn.execute.side_effect = [upsert_res, existing_src_res, insert_src_res, snapshot_res]

        csv_text = "name,repo,branch\nGamma,org/gamma,main\n"
        result = await sync_registry_csv(conn, uuid.uuid4(), uuid.uuid4(), csv_text)
        assert result.tools_upserted == 1
        assert result.sources_ensured == 1
        assert result.issues_count == 0
        assert conn.execute.await_count == 4

    async def test_job_needs_a_csv_or_google_drive(self) -> None:
        job = jobs.ClaimedJob(
            id=uuid.uuid4(), kind=REGISTRY_SYNC_KIND, payload={}, attempts=1, max_attempts=3
        )
        with (
            patch("src.modules.platform.db.transaction", _fake_transaction),
            patch(f"{_MODULE}._ensure_registry_source", AsyncMock(return_value=(1, 2, None))),
            patch(f"{_MODULE}.get_onestop_settings", return_value=_settings(None)),
            pytest.raises(ConfigurationError, match="GDRIVE_REGISTRY_FOLDER_ID"),
        ):
            await _handle_registry_sync(job)


@pytest.mark.integration
async def test_second_sync_updates_the_tool_and_keeps_blank_cells(
    db_conn: AsyncConnection,
) -> None:
    space_id = (
        await db_conn.execute(
            sa.insert(t_spaces)
            .values(slug=f"s-{uuid.uuid4().hex}", name="S")
            .returning(t_spaces.c.id)
        )
    ).scalar_one()
    registry_id = (
        await db_conn.execute(
            sa.insert(t_sources)
            .values(space_id=space_id, kind="drive_registry")
            .returning(t_sources.c.id)
        )
    ).scalar_one()
    header = "name,summary,status,repo,branch\n"
    await sync_registry_csv(
        db_conn, space_id, registry_id, header + "Zeta,First,Live,https://github.com/org/zeta,dev\n"
    )
    await db_conn.execute(
        sa.update(t_sources).where(t_sources.c.kind == "github_repo").values(last_revision="abc")
    )
    result = await sync_registry_csv(
        db_conn, space_id, registry_id, header + "Zeta,,deprecated,org/zeta2,\nBad,x,?,,\n"
    )
    assert (result.tools_upserted, result.issues_count) == (2, 1)

    tool = (await db_conn.execute(sa.select(t_tools).where(t_tools.c.slug == "zeta"))).one()
    assert (tool.summary, tool.status) == ("First", "deprecated")
    source = (
        await db_conn.execute(sa.select(t_sources).where(t_sources.c.tool_id == tool.id))
    ).one()
    assert source.locator == {"repo": "org/zeta2", "branch": "dev"}
    assert source.last_revision is None


@pytest.mark.integration
@pytest.mark.parametrize("admin_first", [True, False])
async def test_import_never_changes_a_repository_that_an_admin_added(
    db_conn: AsyncConnection, admin_first: bool
) -> None:
    """Review of 1 Jan 2027: the import could overwrite the second repository of a tool."""
    space_id = (
        await db_conn.execute(
            sa.insert(t_spaces)
            .values(slug=f"s-{uuid.uuid4().hex}", name="S")
            .returning(t_spaces.c.id)
        )
    ).scalar_one()
    registry_id = (
        await db_conn.execute(
            sa.insert(t_sources)
            .values(space_id=space_id, kind="drive_registry")
            .returning(t_sources.c.id)
        )
    ).scalar_one()
    admin_id = (
        await db_conn.execute(
            sa.insert(t_users)
            .values(email=f"{uuid.uuid4()}@example.com", role="admin", is_active=True)
            .returning(t_users.c.id)
        )
    ).scalar_one()

    async def _import(repo: str) -> list[uuid.UUID]:
        csv = f"name,repo\nTwo Repos,{repo}\n"
        return (await sync_registry_csv(db_conn, space_id, registry_id, csv)).changed_sources

    async def _repos() -> dict[str, str]:
        rows = await db_conn.execute(
            sa.select(t_sources.c.locator).where(t_sources.c.tool_id == tool["id"])
        )
        return {row.locator["repo"]: row.locator["branch"] for row in rows}

    await _import("" if admin_first else "org/main")
    tool = (
        (await db_conn.execute(sa.select(t_tools).where(t_tools.c.slug == "two-repos")))
        .mappings()
        .one()
    )
    docs = {"repo": "org/docs", "branch": "stable"}
    assert await _add_source(db_conn, tool, "github_repo", docs, admin_id) is not None
    assert len(await _import("org/main")) == (1 if admin_first else 0)

    # A sync stamps the row of the main repository, which moves it behind the other one.
    await db_conn.execute(
        sa.update(t_sources)
        .where(t_sources.c.locator["repo"].astext == "org/main")
        .values(last_revision="abc")
    )
    await db_conn.execute(sa.text("ANALYZE onestop.sources"))
    assert await _import("org/main") == []
    assert await _repos() == {"org/main": "main", "org/docs": "stable"}

    # A new address in the list changes only the repository that came from the list.
    assert len(await _import("org/renamed")) == 1
    assert await _repos() == {"org/renamed": "main", "org/docs": "stable"}

    # The list now names the repository that the admin linked already.
    assert await _import("Org/Docs") == []
    assert await _repos() == {"org/renamed": "main", "org/docs": "stable"}


@pytest.mark.integration
async def test_google_drive_sync_end_to_end(db_conn: AsyncConnection) -> None:
    """New tools get a repo sync, an unchanged file is skipped, a renamed tool stays one tool."""

    @asynccontextmanager
    async def _tx() -> AsyncGenerator[AsyncConnection, None]:
        yield db_conn

    header = ["ID", "Tool", "GitHub"]
    drive = MagicMock()
    drive.__enter__.return_value = drive
    job = jobs.ClaimedJob(
        id=uuid.uuid4(), kind=REGISTRY_SYNC_KIND, payload={}, attempts=1, max_attempts=3
    )

    async def _sync(modified: str, *rows: list[object]) -> None:
        drive.find_file.return_value = DriveFile(
            id="f1", name="Tools.xlsx", mime_type=XLSX_MIME, modified_time=modified
        )
        drive.download.return_value = _workbook(header, *rows)
        with (
            patch("src.modules.platform.db.transaction", _tx),
            patch(f"{_MODULE}.get_onestop_settings", return_value=_settings("key")),
            patch(f"{_MODULE}.GoogleDriveClient", return_value=drive),
        ):
            await _handle_registry_sync(job)

    await _sync("monday", ["T-1", "Omega", "org/omega"])
    await _sync("monday", ["T-1", "Ignored", "org/omega"])
    assert drive.download.call_count == 1
    await _sync("tuesday", ["T-1", "Omega Two", "org/omega"])

    tools = (
        await db_conn.execute(
            sa.select(t_tools.c.slug, t_tools.c.name).where(t_tools.c.registry_row_key == "T-1")
        )
    ).all()
    assert [tuple(tool) for tool in tools] == [("omega", "Omega Two")]
    syncs = await db_conn.execute(
        sa.select(sa.func.count()).where(t_jobs.c.kind == "ingestion.sync_source")
    )
    assert syncs.scalar_one() == 1


@pytest.mark.integration
async def test_drive_sync_is_queued_once_and_only_when_set_up(db_conn: AsyncConnection) -> None:
    with patch(f"{_MODULE}.get_onestop_settings", return_value=_settings(None)):
        assert await enqueue_registry_sync(db_conn) is None
    with patch(f"{_MODULE}.get_onestop_settings", return_value=_settings("key")):
        first = await enqueue_registry_sync(db_conn)
        assert first is not None
        assert await enqueue_registry_sync(db_conn) == first
