"""Unit tests for src.modules.retrieval.hybrid.

Tests cover the dataclasses, SQL access-filter invariant (R-03), the row
mapper, and the mocked hybrid_search call — no database required.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.modules.retrieval.hybrid import (
    _HYBRID_SQL,
    ChunkMatch,
    RetrievalParams,
    _row_to_chunk_match,
    hybrid_search,
)

# ---------------------------------------------------------------------------
# RetrievalParams
# ---------------------------------------------------------------------------


class TestRetrievalParams:
    def test_required_fields(self) -> None:
        sid = uuid.uuid4()
        p = RetrievalParams(space_id=sid, query="how do I deploy?", query_vector=[0.0] * 384)
        assert p.space_id == sid
        assert p.query == "how do I deploy?"
        assert len(p.query_vector) == 384

    def test_defaults(self) -> None:
        p = RetrievalParams(space_id=uuid.uuid4(), query="q", query_vector=[])
        assert p.tool_id is None
        assert p.include_catalog is True
        assert p.can_see_restricted is False

    def test_frozen(self) -> None:
        p = RetrievalParams(space_id=uuid.uuid4(), query="q", query_vector=[])
        with pytest.raises(AttributeError):
            p.query = "changed"  # type: ignore[misc]

    def test_tool_id_set(self) -> None:
        tid = uuid.uuid4()
        p = RetrievalParams(
            space_id=uuid.uuid4(),
            query="q",
            query_vector=[],
            tool_id=tid,
            include_catalog=False,
            can_see_restricted=True,
        )
        assert p.tool_id == tid
        assert p.include_catalog is False
        assert p.can_see_restricted is True


# ---------------------------------------------------------------------------
# ChunkMatch
# ---------------------------------------------------------------------------


class TestChunkMatch:
    def _make(self) -> ChunkMatch:
        return ChunkMatch(
            chunk_id=uuid.uuid4(),
            rrf_score=0.05,
            tool_id=uuid.uuid4(),
            document_version_id=uuid.uuid4(),
            ordinal=2,
            heading_path=["Root", "Sub"],
            text="Content here.",
            token_count=10,
            doc_type="guide",
            doc_date=date(2025, 6, 1),
            authoritative=True,
            restricted=False,
            document_id=uuid.uuid4(),
            path="docs/guide.md",
            title="Guide",
            adr_status=None,
        )

    def test_fields_accessible(self) -> None:
        m = self._make()
        assert m.doc_type == "guide"
        assert m.heading_path == ["Root", "Sub"]
        assert m.authoritative is True
        assert m.adr_status is None

    def test_nullable_title(self) -> None:
        m = self._make()
        m.title = None
        assert m.title is None

    def test_adr_status_set(self) -> None:
        m = self._make()
        m.adr_status = "superseded"
        assert m.adr_status == "superseded"


# ---------------------------------------------------------------------------
# SQL access-filter invariant (ARCHITECTURE R-03)
# ---------------------------------------------------------------------------


class TestHybridSQLAccessFilters:
    """Every CTE must contain the full access filter so no branch leaks chunks."""

    def _cte_body(self, cte_name: str) -> str:
        """Extract the SQL text from inside the named CTE's SELECT...LIMIT block."""
        start = _HYBRID_SQL.find(f"{cte_name} AS (")
        assert start != -1, f"CTE '{cte_name}' not found in SQL"
        # Find the closing paren of the CTE (search for 'LIMIT' as the end marker)
        end = _HYBRID_SQL.find("LIMIT", start)
        return _HYBRID_SQL[start:end]

    def test_vec_has_space_id_filter(self) -> None:
        assert "c.space_id = p.space_id" in self._cte_body("vec")

    def test_vec_has_restricted_filter(self) -> None:
        assert "NOT c.restricted OR :can_see_restricted" in self._cte_body("vec")

    def test_vec_has_tool_id_filter(self) -> None:
        assert ":tool_id" in self._cte_body("vec")

    def test_vec_has_min_cosine_similarity_filter(self) -> None:
        assert ":min_cosine_sim" in self._cte_body("vec")

    def test_kw_has_space_id_filter(self) -> None:
        assert "c.space_id = p.space_id" in self._cte_body("kw")

    def test_kw_has_restricted_filter(self) -> None:
        assert "NOT c.restricted OR :can_see_restricted" in self._cte_body("kw")

    def test_kw_has_tool_id_filter(self) -> None:
        assert ":tool_id" in self._cte_body("kw")

    def test_name_has_space_id_filter(self) -> None:
        assert "c.space_id = p.space_id" in self._cte_body("name")

    def test_name_has_restricted_filter(self) -> None:
        assert "NOT c.restricted OR :can_see_restricted" in self._cte_body("name")

    def test_name_has_tool_id_filter(self) -> None:
        assert ":tool_id" in self._cte_body("name")

    @pytest.mark.parametrize("cte", ["vec", "kw", "name"])
    def test_cte_excludes_deleted_documents(self, cte: str) -> None:
        body = self._cte_body(cte)
        assert "JOIN onestop.documents d" in body
        assert "NOT d.is_deleted" in body


# ---------------------------------------------------------------------------
# _row_to_chunk_match
# ---------------------------------------------------------------------------


class TestRowToChunkMatch:
    def _row(self, **overrides: Any) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "chunk_id": uuid.uuid4(),
            "rrf_score": 0.03,
            "tool_id": uuid.uuid4(),
            "document_version_id": uuid.uuid4(),
            "ordinal": 1,
            "heading_path": ["H1", "H2"],
            "text": "Hello world.",
            "token_count": 3,
            "doc_type": "guide",
            "doc_date": date(2025, 1, 10),
            "authoritative": False,
            "restricted": False,
            "document_id": uuid.uuid4(),
            "path": "docs/guide.md",
            "title": "My Guide",
            "adr_status": None,
        }
        defaults.update(overrides)
        return defaults

    def test_basic_mapping(self) -> None:
        row = self._row()
        m = _row_to_chunk_match(row)
        assert m.chunk_id == row["chunk_id"]
        assert m.rrf_score == pytest.approx(0.03)
        assert m.heading_path == ["H1", "H2"]
        assert m.doc_type == "guide"
        assert m.authoritative is False

    def test_null_title_maps_to_none(self) -> None:
        m = _row_to_chunk_match(self._row(title=None))
        assert m.title is None

    def test_null_adr_status_maps_to_none(self) -> None:
        m = _row_to_chunk_match(self._row(adr_status=None))
        assert m.adr_status is None

    def test_adr_status_string(self) -> None:
        m = _row_to_chunk_match(self._row(adr_status="superseded"))
        assert m.adr_status == "superseded"

    def test_none_heading_path_becomes_empty_list(self) -> None:
        m = _row_to_chunk_match(self._row(heading_path=None))
        assert m.heading_path == []

    def test_null_doc_date_maps_to_none(self) -> None:
        m = _row_to_chunk_match(self._row(doc_date=None))
        assert m.doc_date is None

    def test_heading_path_is_copy(self) -> None:
        original = ["A", "B"]
        m = _row_to_chunk_match(self._row(heading_path=original))
        m.heading_path.append("C")
        assert original == ["A", "B"]


# ---------------------------------------------------------------------------
# hybrid_search — mocked connection
# ---------------------------------------------------------------------------


def _make_row(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "chunk_id": uuid.uuid4(),
        "rrf_score": 0.05,
        "tool_id": uuid.uuid4(),
        "document_version_id": uuid.uuid4(),
        "ordinal": 0,
        "heading_path": [],
        "text": "Sample.",
        "token_count": 2,
        "doc_type": "guide",
        "doc_date": None,
        "authoritative": False,
        "restricted": False,
        "document_id": uuid.uuid4(),
        "path": "docs/x.md",
        "title": None,
        "adr_status": None,
    }
    defaults.update(overrides)
    return defaults


class TestHybridSearchMocked:
    async def test_returns_empty_list_when_no_rows(self) -> None:
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn = AsyncMock()
        conn.execute.return_value = mock_result

        params = RetrievalParams(space_id=uuid.uuid4(), query="q", query_vector=[0.0] * 384)
        result = await hybrid_search(conn, params)

        assert result == []
        conn.execute.assert_called_once()

    async def test_maps_rows_to_chunk_matches(self) -> None:
        row1 = _make_row(rrf_score=0.08)
        row2 = _make_row(rrf_score=0.04)
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = [row1, row2]
        conn = AsyncMock()
        conn.execute.return_value = mock_result

        params = RetrievalParams(space_id=uuid.uuid4(), query="q", query_vector=[0.0] * 384)
        result = await hybrid_search(conn, params)

        assert len(result) == 2
        assert all(isinstance(m, ChunkMatch) for m in result)
        assert result[0].rrf_score == pytest.approx(0.08)
        assert result[1].rrf_score == pytest.approx(0.04)

    async def test_passes_all_params_to_execute(self) -> None:
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn = AsyncMock()
        conn.execute.return_value = mock_result

        sid = uuid.uuid4()
        tid = uuid.uuid4()
        params = RetrievalParams(
            space_id=sid,
            query="test query",
            query_vector=[0.1, 0.2],
            tool_id=tid,
            include_catalog=False,
            can_see_restricted=True,
        )
        await hybrid_search(conn, params)

        call_kwargs = conn.execute.call_args
        bind = call_kwargs.args[1]
        assert bind["space_id"] == str(sid)
        assert bind["q"] == "test query"
        assert bind["can_see_restricted"] is True
        assert bind["tool_id"] == str(tid)
        assert bind["include_catalog"] is False
        assert bind["min_cosine_sim"] == 0.0

    async def test_tool_id_none_passes_none(self) -> None:
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchall.return_value = []
        conn = AsyncMock()
        conn.execute.return_value = mock_result

        params = RetrievalParams(space_id=uuid.uuid4(), query="q", query_vector=[], tool_id=None)
        await hybrid_search(conn, params)

        bind = conn.execute.call_args.args[1]
        assert bind["tool_id"] is None
