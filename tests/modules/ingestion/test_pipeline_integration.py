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

from src.modules.catalog.review import _upsert_card_document
from src.modules.catalog.schemas import ToolCard
from src.modules.ingestion.pipeline import (
    ScanHit,
    index_document,
    sync_source,
)
from src.modules.ingestion.sync import enqueue_sync_source
from src.modules.platform import jobs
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


class _VersionedProvider(_FakeProvider):
    """Also knows the version of each file, and counts what is read."""

    def __init__(self, revision: str, files: dict[str, str], skipped: dict[str, str]) -> None:
        super().__init__(revision, files)
        self.read: list[str] = []
        self._skipped = skipped

    def file_version(self, path: str) -> str:
        return f"hash of {self._files[path]}"

    def skipped_files(self) -> dict[str, str]:
        return self._skipped

    def read_file(self, path: str) -> str | None:
        self.read.append(path)
        return super().read_file(path)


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
    kind: str = "github_repo",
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

    async def test_urls_are_stored_also_for_unchanged_files(self, db_conn: AsyncConnection) -> None:
        """A document gets the address its provider reports at every sync."""

        class _LinkedProvider(_FakeProvider):
            def web_url(self, path: str) -> str:
                return f"https://github.com/acme/bot/blob/{self._revision}/{path}"

        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        for revision in ("rev1", "rev2"):
            provider = _LinkedProvider(revision, {"README.md": "# Same text"})
            await sync_source(db_conn, source_id, provider, _FakeEmbedder())
            url = await db_conn.scalar(
                sa.select(t_documents.c.url).where(t_documents.c.source_id == source_id)
            )
            assert url == f"https://github.com/acme/bot/blob/{revision}/README.md"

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

    async def test_only_changed_files_are_read(self, db_conn: AsyncConnection) -> None:
        """The version of a file decides, and everything else about the sync still works."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        files = {"a.md": "# A", "b.md": "# B", "c.md": "# C"}
        first = _VersionedProvider("r1", files, {"old.doc": "old format"})
        await sync_source(db_conn, source_id, first, _FakeEmbedder())
        assert first.read == ["1stop.yaml", "a.md", "b.md", "c.md"]
        source = await db_conn.execute(sa.select(t_sources).where(t_sources.c.id == source_id))
        assert source.one().status_detail == "Not read: old.doc (old format)."

        yaml = "restricted: [a.md]"
        files = {"1stop.yaml": yaml, "a.md": "# A", "b.md": "# B2", "d.md": ""}
        second = _VersionedProvider("r2", files, {})
        result = await sync_source(db_conn, source_id, second, _FakeEmbedder())
        assert second.read == ["1stop.yaml", "b.md", "d.md"]
        assert (result.files_unchanged, result.files_new_version) == (1, 1)
        assert (result.files_deleted, result.files_unreadable) == (1, 1)
        rows = await db_conn.execute(
            sa.select(t_documents).where(t_documents.c.source_id == source_id)
        )
        docs = {row.path: row for row in rows}
        assert docs["a.md"].restricted and not docs["a.md"].is_deleted
        assert docs["c.md"].is_deleted

        # A renamed tool is in every chunk, so everything is read again.
        await db_conn.execute(
            sa.update(t_tools).where(t_tools.c.id == tool_id).values(name="New name")
        )
        third = _VersionedProvider("r3", files, {})
        result = await sync_source(db_conn, source_id, third, _FakeEmbedder())
        assert result.files_new_version == 2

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

    async def test_flag_change_alone_restricts_existing_chunks(
        self, db_conn: AsyncConnection
    ) -> None:
        """Editing only 1stop.yaml must reach documents that did not change."""
        space_id, tool_id = await _create_space_and_tool(db_conn)
        source_id = await _create_source(db_conn, space_id, tool_id)
        files = {"docs/pay.md": "# Pay\n\nSalary bands.\n"}
        await sync_source(db_conn, source_id, _FakeProvider("rev1", files), _FakeEmbedder())

        files = {**files, "1stop.yaml": "restricted: ['docs/**']\n"}
        result = await sync_source(
            db_conn, source_id, _FakeProvider("rev2", files), _FakeEmbedder()
        )
        assert result.files_unchanged >= 1

        rows = await db_conn.execute(
            sa.text(
                "SELECT d.restricted, c.restricted FROM onestop.documents d"
                " JOIN onestop.document_versions v ON v.document_id = d.id"
                " JOIN onestop.chunks c ON c.document_version_id = v.id"
                " WHERE d.source_id = :s AND d.path = 'docs/pay.md'"
            ),
            {"s": source_id},
        )
        flags = [tuple(r) for r in rows.fetchall()]
        assert flags
        assert set(flags) == {(True, True)}


@pytest.mark.integration
class TestSyncJobs:
    async def test_second_request_reuses_unfinished_job(self, db_conn: AsyncConnection) -> None:
        source_id = uuid.uuid4()
        first = await enqueue_sync_source(db_conn, source_id)
        assert await enqueue_sync_source(db_conn, source_id) == first
        await jobs.complete(db_conn, first)
        assert await enqueue_sync_source(db_conn, source_id) != first

    async def test_job_stuck_on_its_last_attempt_is_closed(self, db_conn: AsyncConnection) -> None:
        job_id = await jobs.enqueue(db_conn, "test.stuck")
        await db_conn.execute(
            sa.text(
                "UPDATE onestop.jobs SET status = 'running', attempts = max_attempts,"
                " locked_at = now() - interval '1 hour' WHERE id = :i"
            ),
            {"i": job_id},
        )
        assert await jobs.claim(db_conn, "w", ["test.stuck"]) is None
        status = await db_conn.execute(
            sa.text("SELECT status FROM onestop.jobs WHERE id = :i"), {"i": job_id}
        )
        assert status.scalar_one() == "dead"


@pytest.mark.integration
class TestPublishedDocuments:
    async def test_card_is_searchable_and_survives_a_repo_sync(
        self, db_conn: AsyncConnection
    ) -> None:
        space_id, tool_id = await _create_space_and_tool(db_conn)
        repo_source = await _create_source(db_conn, space_id, tool_id)
        manual_source = await _create_source(db_conn, space_id, tool_id, kind="manual")
        for problem in ("Runs payroll every month.", "Runs payroll every week."):
            await _upsert_card_document(
                db_conn, manual_source, space_id, tool_id, "test-tool", ToolCard(problem=problem)
            )
            doc_id = (
                await db_conn.execute(
                    sa.select(t_documents.c.id).where(t_documents.c.source_id == manual_source)
                )
            ).scalar_one()
            assert await index_document(db_conn, doc_id, _FakeEmbedder()) == 1
            assert await index_document(db_conn, doc_id, _FakeEmbedder()) == 0
        # Chunks from before the header line was added are replaced.
        await db_conn.execute(sa.update(t_chunks).values(text="No header."))
        assert await index_document(db_conn, doc_id, _FakeEmbedder()) == 1

        await sync_source(
            db_conn, repo_source, _FakeProvider("rev1", {"README.md": "# Hi"}), _FakeEmbedder()
        )
        texts = await db_conn.execute(
            sa.text(
                "SELECT c.text FROM onestop.chunks c"
                " JOIN onestop.document_versions v ON v.id = c.document_version_id"
                " JOIN onestop.documents d ON d.id = v.document_id"
                " WHERE d.id = :d AND c.is_active AND NOT d.is_deleted"
            ),
            {"d": doc_id},
        )
        active = [r[0] for r in texts.fetchall()]
        assert len(active) == 1
        assert "every week" in active[0]
