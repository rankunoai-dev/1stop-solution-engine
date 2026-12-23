"""Integration tests for the transactional ingestion pipeline (R1.8).

Requires a running Postgres test database (``docker compose up -d db``).
All tests are marked ``integration`` and excluded from the unit-test run.

Scenarios
---------
1. Unchanged revision  → SyncResult.source_skipped = True, no DB writes
2. New file            → document + version + chunks inserted
3. Changed file        → new version, old chunks retired, new chunks active
4. Deleted file        → document.is_deleted = True
5. Quarantined file    → quarantine_items row, file NOT ingested
6. Idempotent rerun    → same revision skipped on second call
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.ingestion.pipeline import (
    ScanHit,
    sync_source,
)
from src.modules.platform.tables import (
    t_chunks,
    t_document_versions,
    t_documents,
    t_quarantine_items,
    t_sources,
    t_spaces,
    t_tools,
)

# ---------------------------------------------------------------------------
# Fake provider and embedder
# ---------------------------------------------------------------------------


class _FakeProvider:
    """In-memory content provider for integration tests."""

    def __init__(self, revision: str, files: dict[str, str]) -> None:
        self._revision = revision
        self._files = dict(files)

    def current_revision(self) -> str:
        return self._revision

    def list_paths(self) -> list[str]:
        return list(self._files)

    def read_file(self, path: str) -> str | None:
        return self._files.get(path)


class _FakeEmbedder:
    """Returns deterministic zero vectors (384-dim) for any text."""

    model_name = "fake/zero-384"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.0] * 384 for _ in texts]


class _HitScanner:
    """Flags any file whose content contains 'TOP_SECRET'."""

    def scan(self, path: str, content: str) -> list[ScanHit]:
        if "TOP_SECRET" in content:
            return [ScanHit(path=path, rule_id="keyword-top-secret")]
        return []


# ---------------------------------------------------------------------------
# DB setup helpers
# ---------------------------------------------------------------------------


async def _create_space_and_tool(conn: AsyncConnection) -> tuple[uuid.UUID, uuid.UUID]:
    """Insert a space + tool row and return (space_id, tool_id)."""
    space_id = uuid.uuid4()
    tool_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_spaces).values(id=space_id, slug="test-space", name="Test Space")
    )
    await conn.execute(
        sa.insert(t_tools).values(
            id=tool_id,
            space_id=space_id,
            slug="test-tool",
            name="Test Tool",
        )
    )
    return space_id, tool_id


async def _create_source(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    *,
    kind: str = "test",
    last_revision: str | None = None,
) -> uuid.UUID:
    """Insert a source row and return its id."""
    source_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_sources).values(
            id=source_id,
            space_id=space_id,
            tool_id=tool_id,
            kind=kind,
            last_revision=last_revision,
        )
    )
    return source_id


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestSyncSourceIntegration:
    async def test_source_skipped_when_revision_unchanged(self, db_conn: AsyncConnection) -> None:
        """When last_revision == current_revision the pipeline exits early."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id, last_revision="abc123")
        provider = _FakeProvider(revision="abc123", files={"README.md": "# Hello"})
        result = await sync_source(db_conn, source_id, provider, _FakeEmbedder())
        assert result.source_skipped is True

    async def test_new_file_creates_doc_version_chunks(self, db_conn: AsyncConnection) -> None:
        """A new source file produces document, version, and chunk rows."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        provider = _FakeProvider(
            revision="rev1",
            files={"README.md": "# Hello World\n\nThis is the guide content.\n"},
        )
        result = await sync_source(db_conn, source_id, provider, _FakeEmbedder())

        assert result.source_skipped is False
        assert result.files_new_version == 1
        assert result.chunks_inserted > 0
        assert result.files_unchanged == 0

        docs = (
            await db_conn.execute(
                sa.select(t_documents).where(t_documents.c.source_id == source_id)
            )
        ).fetchall()
        assert len(docs) == 1
        assert docs[0].path == "README.md"
        assert docs[0].is_deleted is False

        versions = (
            await db_conn.execute(
                sa.select(t_document_versions).where(
                    t_document_versions.c.document_id == docs[0].id
                )
            )
        ).fetchall()
        assert len(versions) == 1

    async def test_unchanged_file_skipped(self, db_conn: AsyncConnection) -> None:
        """Re-syncing with identical content increments files_unchanged."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        files = {"guide.md": "# Guide\n\nContent here.\n"}
        provider = _FakeProvider(revision="rev1", files=files)

        await sync_source(db_conn, source_id, provider, _FakeEmbedder())

        # Second sync with a new revision but the same file content
        provider2 = _FakeProvider(revision="rev2", files=files)
        result = await sync_source(db_conn, source_id, provider2, _FakeEmbedder())

        assert result.files_unchanged == 1
        assert result.files_new_version == 0

    async def test_changed_file_new_version_old_chunks_retired(
        self, db_conn: AsyncConnection
    ) -> None:
        """A changed file creates a new version and retires old chunks."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)

        provider1 = _FakeProvider(revision="rev1", files={"guide.md": "# Guide\n\nOld content.\n"})
        r1 = await sync_source(db_conn, source_id, provider1, _FakeEmbedder())
        assert r1.files_new_version == 1

        provider2 = _FakeProvider(
            revision="rev2",
            files={"guide.md": "# Guide\n\nNew content that is different.\n"},
        )
        r2 = await sync_source(db_conn, source_id, provider2, _FakeEmbedder())
        assert r2.files_new_version == 1
        assert r2.chunks_retired > 0

        # Old chunks must be inactive
        doc = (
            await db_conn.execute(
                sa.select(t_documents).where(t_documents.c.source_id == source_id)
            )
        ).fetchone()
        active_count = (
            await db_conn.execute(
                sa.select(sa.func.count())
                .select_from(t_chunks)
                .where(
                    t_chunks.c.document_version_id != doc.current_version_id,
                    t_chunks.c.is_active.is_(True),
                )
            )
        ).scalar()
        assert active_count == 0

    async def test_deleted_file_marked_is_deleted(self, db_conn: AsyncConnection) -> None:
        """A file removed from the source has is_deleted set to True."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)

        provider1 = _FakeProvider(revision="rev1", files={"guide.md": "# Guide\n\nContent.\n"})
        await sync_source(db_conn, source_id, provider1, _FakeEmbedder())

        # Remove the file from the source
        provider2 = _FakeProvider(revision="rev2", files={})
        result = await sync_source(db_conn, source_id, provider2, _FakeEmbedder())

        assert result.files_deleted == 1

        doc = (
            await db_conn.execute(
                sa.select(t_documents).where(t_documents.c.source_id == source_id)
            )
        ).fetchone()
        assert doc.is_deleted is True

        active_chunks = (
            await db_conn.execute(
                sa.select(sa.func.count())
                .select_from(t_chunks)
                .where(
                    t_chunks.c.document_version_id == doc.current_version_id,
                    t_chunks.c.is_active.is_(True),
                )
            )
        ).scalar()
        assert active_chunks == 0

    async def test_quarantined_file_not_ingested(self, db_conn: AsyncConnection) -> None:
        """A file flagged by the scanner creates a quarantine_items row."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)

        provider = _FakeProvider(
            revision="rev1",
            files={"secrets.md": "Here is my TOP_SECRET key: XYZ"},
        )
        result = await sync_source(
            db_conn, source_id, provider, _FakeEmbedder(), scanner=_HitScanner()
        )

        assert result.files_quarantined == 1
        assert result.files_new_version == 0

        quarantine_rows = (
            await db_conn.execute(
                sa.select(t_quarantine_items).where(t_quarantine_items.c.source_id == source_id)
            )
        ).fetchall()
        assert len(quarantine_rows) == 1
        assert quarantine_rows[0].rule == "keyword-top-secret"

    async def test_idempotent_rerun(self, db_conn: AsyncConnection) -> None:
        """Running sync twice with the same revision is a no-op on the second run."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        provider = _FakeProvider(revision="rev1", files={"README.md": "# Title\n\nContent.\n"})
        await sync_source(db_conn, source_id, provider, _FakeEmbedder())

        # Same revision again → skipped
        result = await sync_source(db_conn, source_id, provider, _FakeEmbedder())
        assert result.source_skipped is True
