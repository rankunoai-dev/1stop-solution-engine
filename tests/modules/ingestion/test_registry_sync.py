"""Unit tests for the Google Drive registry parser and sync handler."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.gdrive.registry import parse_registry_csv, slugify_tool_name
from src.modules.ingestion.registry_sync import (
    REGISTRY_SYNC_KIND,
    _handle_registry_sync,
    register_handlers,
    sync_registry_csv,
)
from src.modules.platform import jobs
from src.modules.platform.tables import t_sources, t_spaces, t_tools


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

    async def test_job_without_csv_fails(self) -> None:
        job = jobs.ClaimedJob(
            id=uuid.uuid4(), kind=REGISTRY_SYNC_KIND, payload={}, attempts=1, max_attempts=3
        )
        with pytest.raises(ValueError, match="csv"):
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
