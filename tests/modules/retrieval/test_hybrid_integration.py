"""Integration tests for the hybrid retrieval engine (R1.9).

Requires a running Postgres test database (``docker compose up -d db``).
All tests are marked ``integration`` and excluded from the CI unit-test run.

Scenarios
---------
1. FTS branch:        keyword in chunk text → chunk in results
2. Trigram branch:    query similar to tool name → chunk in results
3. Access filter:     restricted chunk excluded when can_see_restricted=False
4. Access filter:     restricted chunk included when can_see_restricted=True
5. Scope filter:      tool_id scoping excludes other-tool chunks
6. rank_chunks:       scope boost raises scoped chunk above unscoped one
"""

from __future__ import annotations

import json
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform.tables import (
    t_chunks,
    t_document_versions,
    t_documents,
    t_sources,
    t_spaces,
    t_tools,
)
from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search
from src.modules.retrieval.ranking import RankingWeights, rank_chunks

# ---------------------------------------------------------------------------
# Shared embedding helpers
# ---------------------------------------------------------------------------

_EMBED_DIM = 384


def _vec() -> str:
    """Return a json-encoded non-zero unit-ish vector pgvector can accept."""
    return json.dumps([0.001] * _EMBED_DIM)


def _query_vec() -> list[float]:
    return [0.001] * _EMBED_DIM


# ---------------------------------------------------------------------------
# DB setup helpers
# ---------------------------------------------------------------------------


async def _create_space(conn: AsyncConnection, slug: str = "test-space") -> uuid.UUID:
    sid = uuid.uuid4()
    await conn.execute(sa.insert(t_spaces).values(id=sid, slug=slug, name=slug))
    return sid


async def _create_tool(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    *,
    name: str = "Test Tool",
    slug: str | None = None,
) -> uuid.UUID:
    tid = uuid.uuid4()
    await conn.execute(
        sa.insert(t_tools).values(
            id=tid,
            space_id=space_id,
            slug=slug or name.lower().replace(" ", "-"),
            name=name,
        )
    )
    return tid


async def _create_source(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
) -> uuid.UUID:
    src_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_sources).values(
            id=src_id, space_id=space_id, tool_id=tool_id, kind="github_repo"
        )
    )
    return src_id


async def _create_doc_and_version(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    path: str = "docs/guide.md",
    title: str = "Guide",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Create a document + version pair; returns (document_id, version_id)."""
    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_documents).values(
            id=doc_id,
            space_id=space_id,
            tool_id=tool_id,
            source_id=source_id,
            path=path,
            title=title,
            doc_type="guide",
            authoritative=False,
            restricted=False,
        )
    )
    await conn.execute(
        sa.insert(t_document_versions).values(
            id=ver_id,
            document_id=doc_id,
            revision="rev1",
            content_hash="abc",
            raw_content="content",
            byte_size=7,
        )
    )
    await conn.execute(
        sa.update(t_documents).where(t_documents.c.id == doc_id).values(current_version_id=ver_id)
    )
    return doc_id, ver_id


async def _insert_chunk(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    version_id: uuid.UUID,
    *,
    text: str,
    ordinal: int = 0,
    doc_type: str = "guide",
    authoritative: bool = False,
    restricted: bool = False,
    is_active: bool = True,
) -> uuid.UUID:
    chunk_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_chunks).values(
            id=chunk_id,
            space_id=space_id,
            tool_id=tool_id,
            document_version_id=version_id,
            ordinal=ordinal,
            heading_path=[],
            text=text,
            token_count=len(text.split()),
            doc_type=doc_type,
            authoritative=authoritative,
            restricted=restricted,
            is_active=is_active,
            embedding=_vec(),
            embedding_model="test/fake",
        )
    )
    return chunk_id


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestHybridSearchIntegration:
    async def test_fts_match_returns_chunk(self, db_conn: AsyncConnection) -> None:
        """A chunk whose text matches the FTS query appears in results."""
        sid = await _create_space(db_conn)
        tid = await _create_tool(db_conn, sid)
        src = await _create_source(db_conn, sid, tid)
        doc_id, ver_id = await _create_doc_and_version(db_conn, sid, tid, src)
        chunk_id = await _insert_chunk(
            db_conn, sid, tid, ver_id, text="deployment configuration guide for staging"
        )

        params = RetrievalParams(
            space_id=sid,
            query="deployment configuration",
            query_vector=_query_vec(),
        )
        results = await hybrid_search(db_conn, params)
        chunk_ids = [m.chunk_id for m in results]
        assert chunk_id in chunk_ids

    async def test_trigram_match_returns_chunk(self, db_conn: AsyncConnection) -> None:
        """A chunk from a tool whose name matches the query appears via name CTE."""
        sid = await _create_space(db_conn)
        tid = await _create_tool(db_conn, sid, name="RankPilot", slug="rankpilot")
        src = await _create_source(db_conn, sid, tid)
        doc_id, ver_id = await _create_doc_and_version(db_conn, sid, tid, src)
        chunk_id = await _insert_chunk(
            db_conn, sid, tid, ver_id, text="This is a chunk from RankPilot."
        )

        params = RetrievalParams(
            space_id=sid,
            query="rankpilot",
            query_vector=_query_vec(),
        )
        results = await hybrid_search(db_conn, params)
        chunk_ids = [m.chunk_id for m in results]
        assert chunk_id in chunk_ids

    async def test_restricted_chunk_not_returned_to_staff(self, db_conn: AsyncConnection) -> None:
        """Restricted chunk is excluded when can_see_restricted=False."""
        sid = await _create_space(db_conn)
        tid = await _create_tool(db_conn, sid)
        src = await _create_source(db_conn, sid, tid)
        doc_id, ver_id = await _create_doc_and_version(db_conn, sid, tid, src)
        await _insert_chunk(
            db_conn,
            sid,
            tid,
            ver_id,
            text="confidential restricted deployment information",
            restricted=True,
        )

        params = RetrievalParams(
            space_id=sid,
            query="deployment information",
            query_vector=_query_vec(),
            can_see_restricted=False,
        )
        results = await hybrid_search(db_conn, params)
        assert all(not m.restricted for m in results)

    async def test_restricted_chunk_returned_for_admin(self, db_conn: AsyncConnection) -> None:
        """Restricted chunk is included when can_see_restricted=True."""
        sid = await _create_space(db_conn)
        tid = await _create_tool(db_conn, sid)
        src = await _create_source(db_conn, sid, tid)
        doc_id, ver_id = await _create_doc_and_version(db_conn, sid, tid, src)
        chunk_id = await _insert_chunk(
            db_conn,
            sid,
            tid,
            ver_id,
            text="confidential restricted deployment information",
            restricted=True,
        )

        params = RetrievalParams(
            space_id=sid,
            query="deployment information",
            query_vector=_query_vec(),
            can_see_restricted=True,
        )
        results = await hybrid_search(db_conn, params)
        chunk_ids = [m.chunk_id for m in results]
        assert chunk_id in chunk_ids

    async def test_inactive_chunk_not_returned(self, db_conn: AsyncConnection) -> None:
        """Retired (is_active=False) chunks are never included."""
        sid = await _create_space(db_conn)
        tid = await _create_tool(db_conn, sid)
        src = await _create_source(db_conn, sid, tid)
        doc_id, ver_id = await _create_doc_and_version(db_conn, sid, tid, src)
        await _insert_chunk(
            db_conn,
            sid,
            tid,
            ver_id,
            text="outdated deployment procedure steps",
            is_active=False,
        )

        params = RetrievalParams(
            space_id=sid,
            query="deployment procedure",
            query_vector=_query_vec(),
        )
        results = await hybrid_search(db_conn, params)
        assert results == []

    async def test_scope_filter_excludes_other_tool(self, db_conn: AsyncConnection) -> None:
        """With tool_id set and include_catalog=False, only that tool's chunks appear."""
        sid = await _create_space(db_conn)
        tid_a = await _create_tool(db_conn, sid, name="Tool A", slug="tool-a")
        tid_b = await _create_tool(db_conn, sid, name="Tool B", slug="tool-b")
        src_a = await _create_source(db_conn, sid, tid_a)
        src_b = await _create_source(db_conn, sid, tid_b)
        _, ver_a = await _create_doc_and_version(db_conn, sid, tid_a, src_a, path="a.md")
        _, ver_b = await _create_doc_and_version(db_conn, sid, tid_b, src_b, path="b.md")
        # Both tools have matching text
        chunk_a = await _insert_chunk(
            db_conn, sid, tid_a, ver_a, text="database migration rollback procedure"
        )
        await _insert_chunk(
            db_conn, sid, tid_b, ver_b, text="database migration rollback procedure"
        )

        params = RetrievalParams(
            space_id=sid,
            query="database migration rollback",
            query_vector=_query_vec(),
            tool_id=tid_a,
            include_catalog=False,
        )
        results = await hybrid_search(db_conn, params)
        tool_ids = {m.tool_id for m in results}
        assert tool_ids == {tid_a}
        assert chunk_a in [m.chunk_id for m in results]

    async def test_space_isolation(self, db_conn: AsyncConnection) -> None:
        """Chunks in a different space are never returned."""
        sid_a = await _create_space(db_conn, slug="space-a")
        sid_b = await _create_space(db_conn, slug="space-b")
        tid_a = await _create_tool(db_conn, sid_a)
        tid_b = await _create_tool(db_conn, sid_b, slug="test-tool-b")
        src_a = await _create_source(db_conn, sid_a, tid_a)
        src_b = await _create_source(db_conn, sid_b, tid_b)
        _, ver_a = await _create_doc_and_version(db_conn, sid_a, tid_a, src_a)
        _, ver_b = await _create_doc_and_version(db_conn, sid_b, tid_b, src_b)
        await _insert_chunk(db_conn, sid_b, tid_b, ver_b, text="cross-space leak test chunk")

        params = RetrievalParams(
            space_id=sid_a,
            query="cross-space leak test",
            query_vector=_query_vec(),
        )
        results = await hybrid_search(db_conn, params)
        space_ids = {m.tool_id for m in results}
        # None of the returned chunks should belong to tool_b (from space_b)
        assert tid_b not in space_ids

    async def test_rank_chunks_scope_boost_raises_ranking(self, db_conn: AsyncConnection) -> None:
        """Chunk from scope_tool_id ranks above a slightly higher-rrf unscoped chunk."""
        sid = await _create_space(db_conn)
        tid_a = await _create_tool(db_conn, sid, name="Scoped Tool", slug="scoped")
        tid_b = await _create_tool(db_conn, sid, name="Other Tool", slug="other")
        src_a = await _create_source(db_conn, sid, tid_a)
        src_b = await _create_source(db_conn, sid, tid_b)
        _, ver_a = await _create_doc_and_version(db_conn, sid, tid_a, src_a, path="a.md")
        _, ver_b = await _create_doc_and_version(db_conn, sid, tid_b, src_b, path="b.md")
        await _insert_chunk(
            db_conn, sid, tid_a, ver_a, text="continuous integration pipeline setup"
        )
        await _insert_chunk(
            db_conn, sid, tid_b, ver_b, text="continuous integration pipeline setup"
        )

        params = RetrievalParams(
            space_id=sid,
            query="continuous integration",
            query_vector=_query_vec(),
        )
        matches = await hybrid_search(db_conn, params)
        assert len(matches) >= 1

        w = RankingWeights(scope_boost=1.5, recency_min=1.0)
        ranked = rank_chunks(matches, w, scope_tool_id=tid_a, top_k=10)

        # The first result should belong to the scoped tool
        assert ranked[0].tool_id == tid_a
