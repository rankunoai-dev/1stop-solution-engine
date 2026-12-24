"""Integration tests for migration 0003: knowledge-base tables.

Requires a running Postgres + pgvector instance at TEST_DATABASE_URL.

    docker compose up -d db
    pytest -m integration tests/modules/platform/test_migration_r1.py
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

# ---------------------------------------------------------------------------
# Helpers (same helpers as test_migration.py to keep each file self-contained)
# ---------------------------------------------------------------------------


async def _table_exists(conn: AsyncConnection, table: str) -> bool:
    result = await conn.execute(
        sa.text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'onestop' AND table_name = :t"
        ),
        {"t": table},
    )
    return result.scalar() == 1


async def _index_exists(conn: AsyncConnection, index: str) -> bool:
    result = await conn.execute(
        sa.text("SELECT 1 FROM pg_indexes WHERE schemaname = 'onestop' AND indexname = :i"),
        {"i": index},
    )
    return result.scalar() == 1


async def _column_type(conn: AsyncConnection, table: str, column: str) -> str | None:
    result = await conn.execute(
        sa.text(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema = 'onestop' AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return result.scalar()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestMigration0003:
    """Schema-content checks for the 14 knowledge-base tables."""

    async def test_all_knowledge_tables_exist(self, db_conn: AsyncConnection):
        tables = (
            "tools",
            "sources",
            "documents",
            "document_versions",
            "chunks",
            "tool_cards",
            "handover_answers",
            "quarantine_items",
            "registry_snapshots",
            "conversations",
            "messages",
            "citations",
            "feedback",
            "answer_cache",
        )
        for t in tables:
            assert await _table_exists(db_conn, t), f"table missing: onestop.{t}"

    async def test_key_indexes_exist(self, db_conn: AsyncConnection):
        for idx in (
            "idx_tools_space_status",
            "idx_sources_tool",
            "idx_documents_tool",
            "idx_document_versions_document",
            "idx_chunks_fts",
            "idx_chunks_text_trgm",
            "idx_chunks_active",
            "idx_chunks_embedding",
            "idx_handover_answers_tool",
            "idx_quarantine_source",
            "idx_registry_snapshots_source",
            "idx_conversations_user",
            "idx_messages_conversation",
            "idx_messages_cleanup",
            "idx_citations_message",
            "idx_answer_cache_expires",
        ):
            assert await _index_exists(db_conn, idx), f"index missing: {idx}"

    async def test_fts_column_is_generated(self, db_conn: AsyncConnection):
        """Insert a chunk and verify the generated ``fts`` tsvector is populated."""
        # Grab the seeded space and create scaffolding rows
        space_row = await db_conn.execute(
            sa.text("SELECT id FROM onestop.spaces WHERE slug = 'internal'")
        )
        space_id = space_row.scalar()
        assert space_id is not None

        tool_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.tools (space_id, slug, name) "
                    "VALUES (:sid, 'test-fts', 'FTS Test Tool') "
                    "RETURNING id"
                ),
                {"sid": space_id},
            )
        ).scalar()

        source_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.sources (space_id, tool_id, kind) "
                    "VALUES (:sid, :tid, 'manual') "
                    "RETURNING id"
                ),
                {"sid": space_id, "tid": tool_id},
            )
        ).scalar()

        doc_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.documents "
                    "(space_id, tool_id, source_id, path, doc_type) "
                    "VALUES (:sid, :tid, :srcid, 'README.md', 'readme') "
                    "RETURNING id"
                ),
                {"sid": space_id, "tid": tool_id, "srcid": source_id},
            )
        ).scalar()

        ver_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.document_versions "
                    "(document_id, revision, content_hash, raw_content, byte_size) "
                    "VALUES (:did, 'abc123', 'hash1', 'hello world', 11) "
                    "RETURNING id"
                ),
                {"did": doc_id},
            )
        ).scalar()

        await db_conn.execute(
            sa.text(
                "INSERT INTO onestop.chunks "
                "(space_id, tool_id, document_version_id, ordinal, text, token_count, doc_type) "
                "VALUES (:sid, :tid, :vid, 0, 'quick brown fox', 3, 'readme')"
            ),
            {"sid": space_id, "tid": tool_id, "vid": ver_id},
        )

        result = await db_conn.execute(
            sa.text("SELECT fts IS NOT NULL FROM onestop.chunks WHERE document_version_id = :vid"),
            {"vid": ver_id},
        )
        assert result.scalar() is True, "generated fts column is NULL after insert"

    async def test_tools_slug_unique(self, db_conn: AsyncConnection):
        """Two tools with the same slug violate the unique constraint."""
        import asyncio  # noqa: PLC0415

        space_row = await db_conn.execute(
            sa.text("SELECT id FROM onestop.spaces WHERE slug = 'internal'")
        )
        space_id = space_row.scalar()

        await db_conn.execute(
            sa.text(
                "INSERT INTO onestop.tools (space_id, slug, name) "
                "VALUES (:sid, 'dup-slug', 'Tool A')"
            ),
            {"sid": space_id},
        )
        with pytest.raises(Exception, match="unique|duplicate"):  # noqa: B017
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.tools (space_id, slug, name) "
                    "VALUES (:sid, 'dup-slug', 'Tool B')"
                ),
                {"sid": space_id},
            )
        await asyncio.sleep(0)

    async def test_documents_source_path_unique(self, db_conn: AsyncConnection):
        """Two documents with same (source_id, path) violate the unique constraint."""
        import asyncio  # noqa: PLC0415

        space_row = await db_conn.execute(
            sa.text("SELECT id FROM onestop.spaces WHERE slug = 'internal'")
        )
        space_id = space_row.scalar()

        tool_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.tools (space_id, slug, name) "
                    "VALUES (:sid, 'doc-uq-tool', 'Doc UQ Tool') RETURNING id"
                ),
                {"sid": space_id},
            )
        ).scalar()

        source_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.sources (space_id, tool_id, kind) "
                    "VALUES (:sid, :tid, 'manual') RETURNING id"
                ),
                {"sid": space_id, "tid": tool_id},
            )
        ).scalar()

        await db_conn.execute(
            sa.text(
                "INSERT INTO onestop.documents "
                "(space_id, tool_id, source_id, path, doc_type) "
                "VALUES (:sid, :tid, :src, 'SKILL.md', 'agent_file')"
            ),
            {"sid": space_id, "tid": tool_id, "src": source_id},
        )
        with pytest.raises(Exception, match="unique|duplicate"):  # noqa: B017
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.documents "
                    "(space_id, tool_id, source_id, path, doc_type) "
                    "VALUES (:sid, :tid, :src, 'SKILL.md', 'guide')"
                ),
                {"sid": space_id, "tid": tool_id, "src": source_id},
            )
        await asyncio.sleep(0)

    async def test_feedback_message_user_unique(self, db_conn: AsyncConnection):
        """A user can only submit one feedback entry per message."""
        import asyncio  # noqa: PLC0415

        space_row = await db_conn.execute(
            sa.text("SELECT id FROM onestop.spaces WHERE slug = 'internal'")
        )
        space_id = space_row.scalar()

        user_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.users (email) VALUES ('fb-test@rankuno.com') RETURNING id"
                )
            )
        ).scalar()

        conv_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.conversations (space_id, user_id) "
                    "VALUES (:sid, :uid) RETURNING id"
                ),
                {"sid": space_id, "uid": user_id},
            )
        ).scalar()

        msg_id = (
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.messages (conversation_id, role, content) "
                    "VALUES (:cid, 'assistant', 'hello') RETURNING id"
                ),
                {"cid": conv_id},
            )
        ).scalar()

        await db_conn.execute(
            sa.text(
                "INSERT INTO onestop.feedback (message_id, user_id, rating) VALUES (:mid, :uid, 1)"
            ),
            {"mid": msg_id, "uid": user_id},
        )
        with pytest.raises(Exception, match="unique|duplicate"):  # noqa: B017
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.feedback (message_id, user_id, rating) "
                    "VALUES (:mid, :uid, -1)"
                ),
                {"mid": msg_id, "uid": user_id},
            )
        await asyncio.sleep(0)

    async def test_answer_cache_key_unique(self, db_conn: AsyncConnection):
        """Duplicate cache_key is rejected."""
        import asyncio  # noqa: PLC0415

        space_row = await db_conn.execute(
            sa.text("SELECT id FROM onestop.spaces WHERE slug = 'internal'")
        )
        space_id = space_row.scalar()

        await db_conn.execute(
            sa.text(
                "INSERT INTO onestop.answer_cache "
                "(space_id, cache_key, answer, expires_at) "
                "VALUES (:sid, 'key-abc', 'ans1', now() + interval '1 hour')"
            ),
            {"sid": space_id},
        )
        with pytest.raises(Exception, match="unique|duplicate"):  # noqa: B017
            await db_conn.execute(
                sa.text(
                    "INSERT INTO onestop.answer_cache "
                    "(space_id, cache_key, answer, expires_at) "
                    "VALUES (:sid, 'key-abc', 'ans2', now() + interval '1 hour')"
                ),
                {"sid": space_id},
            )
        await asyncio.sleep(0)

    async def test_hnsw_index_type(self, db_conn: AsyncConnection):
        """The embedding index must be an HNSW (not IVFFlat or btree)."""
        result = await db_conn.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = 'onestop' AND indexname = 'idx_chunks_embedding'"
            )
        )
        defn = result.scalar() or ""
        assert "hnsw" in defn.lower(), f"expected hnsw in index def, got: {defn}"


@pytest.mark.integration
async def test_upgrade_downgrade_upgrade_r1(test_db_url: str):
    """Full round-trip including 0003.

    After ``head``: 11 platform + 14 knowledge + 1 feedback digest = 26 tables.
    After ``downgrade base``: schema is empty.
    Re-upgrade must succeed cleanly.
    """
    from alembic import command  # noqa: PLC0415
    from alembic.config import Config  # noqa: PLC0415
    from sqlalchemy import create_engine, pool, text  # noqa: PLC0415

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", test_db_url)

    engine = create_engine(test_db_url, poolclass=pool.NullPool)
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS onestop CASCADE"))
        conn.execute(text("DROP TABLE IF EXISTS public.alembic_version"))
        conn.commit()
    engine.dispose()

    command.upgrade(cfg, "head")

    engine2 = create_engine(test_db_url, poolclass=pool.NullPool)
    with engine2.connect() as conn:
        result = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables"
                " WHERE table_schema = 'onestop' AND table_name <> 'alembic_version'"
            )
        )
        count = result.scalar()
    engine2.dispose()
    assert count == 26, f"expected 26 tables after full upgrade, got {count}"

    command.downgrade(cfg, "base")

    engine3 = create_engine(test_db_url, poolclass=pool.NullPool)
    with engine3.connect() as conn:
        result = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables"
                " WHERE table_schema = 'onestop' AND table_name <> 'alembic_version'"
            )
        )
        count_after = result.scalar()
    engine3.dispose()
    assert count_after == 0, f"schema should be empty after downgrade, got {count_after}"

    # Re-upgrade must succeed without errors.
    command.upgrade(cfg, "head")
