"""Unit tests for the Google Drive registry parser and sync handler."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

from src.integrations.gdrive.registry import parse_registry_csv, slugify_tool_name
from src.modules.ingestion.registry_sync import (
    REGISTRY_SYNC_KIND,
    register_handlers,
    sync_registry_csv,
)
from src.modules.platform import jobs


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
        existing_src_res.scalar_one_or_none.return_value = None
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
