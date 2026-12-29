"""Unit tests for src.modules.ingestion.pipeline.

Covers all pure helpers, dataclasses, and Protocols without a database
connection.  The integration tests (test_pipeline_integration.py) cover
the async DB operations using a real Postgres instance.
"""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Sequence
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.modules.ingestion.doc_types import AdrStatus, DocType
from src.modules.ingestion.onestop_yaml import OneStopYaml, ParseError
from src.modules.ingestion.pipeline import (
    ContentProvider,
    FileClassification,
    NullScanner,
    ScanHit,
    SecretScanner,
    SourceFile,
    SyncResult,
    _content_hash,
    _mark_deleted_docs,
    _partition_by_scan,
    _record_quarantine,
    _retire_chunks,
    _select_indexable,
    classify_file_meta,
    sync_source,
)

# ---------------------------------------------------------------------------
# SourceFile dataclass
# ---------------------------------------------------------------------------


class TestSourceFile:
    def test_fields(self):
        sf = SourceFile(path="docs/guide.md", content="# Hello")
        assert sf.path == "docs/guide.md"
        assert sf.content == "# Hello"

    def test_mutable(self):
        sf = SourceFile(path="a.md", content="old")
        sf.content = "new"
        assert sf.content == "new"


# ---------------------------------------------------------------------------
# ScanHit dataclass
# ---------------------------------------------------------------------------


class TestScanHit:
    def test_required_fields(self):
        hit = ScanHit(path="secrets.env", rule_id="aws-access-key")
        assert hit.path == "secrets.env"
        assert hit.rule_id == "aws-access-key"
        assert hit.line is None

    def test_with_line(self):
        hit = ScanHit(path="config.py", rule_id="generic-api-key", line=42)
        assert hit.line == 42

    def test_frozen(self):
        hit = ScanHit(path="x.py", rule_id="rule-1")
        with pytest.raises(AttributeError):
            hit.path = "y.py"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# SyncResult dataclass
# ---------------------------------------------------------------------------


class TestSyncResult:
    def test_defaults(self):
        r = SyncResult()
        assert r.source_skipped is False
        assert r.files_unchanged == 0
        assert r.files_new_version == 0
        assert r.chunks_inserted == 0
        assert r.chunks_retired == 0
        assert r.files_quarantined == 0
        assert r.files_deleted == 0

    def test_explicit_values(self):
        r = SyncResult(
            source_skipped=True,
            files_unchanged=3,
            files_new_version=2,
            chunks_inserted=40,
            chunks_retired=15,
            files_quarantined=1,
            files_deleted=1,
        )
        assert r.source_skipped is True
        assert r.files_unchanged == 3


# ---------------------------------------------------------------------------
# FileClassification dataclass
# ---------------------------------------------------------------------------


class TestFileClassification:
    def test_fields(self):
        fc = FileClassification(
            doc_type=DocType.GUIDE,
            adr_status=None,
            title="My Guide",
            doc_date=datetime.date(2025, 1, 15),
            authoritative=True,
            restricted=False,
        )
        assert fc.doc_type == DocType.GUIDE
        assert fc.title == "My Guide"
        assert fc.authoritative is True


# ---------------------------------------------------------------------------
# NullScanner
# ---------------------------------------------------------------------------


class TestNullScanner:
    def test_returns_empty_list(self):
        scanner = NullScanner()
        assert scanner.scan("any/path.md", "any content") == []

    def test_empty_content(self):
        scanner = NullScanner()
        assert scanner.scan("", "") == []

    def test_satisfies_secret_scanner_protocol(self):
        assert isinstance(NullScanner(), SecretScanner)


# ---------------------------------------------------------------------------
# ContentProvider Protocol
# ---------------------------------------------------------------------------


class _FakeProvider:
    def __init__(self, revision: str, paths: list[str], files: dict[str, str]) -> None:
        self._rev = revision
        self._paths = paths
        self._files = files

    def current_revision(self) -> str:
        return self._rev

    def list_paths(self) -> list[str]:
        return list(self._paths)

    def read_file(self, path: str) -> str | None:
        return self._files.get(path)


class TestContentProviderProtocol:
    def test_fake_satisfies_protocol(self):
        p = _FakeProvider("abc", [], {})
        assert isinstance(p, ContentProvider)

    def test_partial_implementation_fails(self):
        class _Missing:
            def current_revision(self) -> str:
                return "x"

        assert not isinstance(_Missing(), ContentProvider)

    def test_current_revision(self):
        p = _FakeProvider("sha123", [], {})
        assert p.current_revision() == "sha123"

    def test_list_paths(self):
        p = _FakeProvider("rev", ["a.md", "b.md"], {})
        assert p.list_paths() == ["a.md", "b.md"]

    def test_read_file_missing(self):
        p = _FakeProvider("rev", [], {})
        assert p.read_file("missing.md") is None


# ---------------------------------------------------------------------------
# _content_hash
# ---------------------------------------------------------------------------


class TestContentHash:
    def test_known_hash(self):
        import hashlib

        text = "hello world"
        expected = hashlib.sha256(text.encode()).hexdigest()
        assert _content_hash(text) == expected

    def test_empty_string(self):
        h = _content_hash("")
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)

    def test_different_contents_differ(self):
        assert _content_hash("a") != _content_hash("b")

    def test_deterministic(self):
        assert _content_hash("same") == _content_hash("same")


# ---------------------------------------------------------------------------
# _select_indexable
# ---------------------------------------------------------------------------


class TestSelectIndexable:
    def test_default_cfg_includes_markdown(self):
        cfg = OneStopYaml()
        paths = ["README.md", "docs/guide.md", "src/app.py", ".env"]
        result = _select_indexable(paths, cfg)
        assert "README.md" in result
        assert "docs/guide.md" in result
        assert "src/app.py" not in result

    def test_exclude_pattern_removes_path(self):
        cfg = OneStopYaml(include=["**/*.md"], exclude=["**/secret*.md"])
        paths = ["docs/guide.md", "docs/secret-keys.md"]
        result = _select_indexable(paths, cfg)
        assert "docs/guide.md" in result
        assert "docs/secret-keys.md" not in result

    def test_empty_paths(self):
        cfg = OneStopYaml()
        assert _select_indexable([], cfg) == []

    def test_empty_include_excludes_all(self):
        cfg = OneStopYaml(include=[])
        paths = ["README.md", "openapi.yaml"]
        assert _select_indexable(paths, cfg) == []


# ---------------------------------------------------------------------------
# _partition_by_scan
# ---------------------------------------------------------------------------


class _HitOnKeyword:
    """Scanner that flags any file whose content contains 'SECRET'."""

    def scan(self, path: str, content: str) -> list[ScanHit]:
        if "SECRET" in content:
            return [ScanHit(path=path, rule_id="keyword-secret")]
        return []


class TestPartitionByScan:
    def test_all_clean(self):
        scanner = NullScanner()
        paths = ["a.md", "b.md"]
        content_map = {"a.md": "safe", "b.md": "safe"}
        clean, hits = _partition_by_scan(paths, content_map, scanner)
        assert clean == ["a.md", "b.md"]
        assert hits == []

    def test_one_quarantined(self):
        scanner = _HitOnKeyword()
        paths = ["ok.md", "bad.md"]
        content_map = {"ok.md": "fine text", "bad.md": "my SECRET key"}
        clean, hits = _partition_by_scan(paths, content_map, scanner)
        assert clean == ["ok.md"]
        assert len(hits) == 1
        assert hits[0].path == "bad.md"
        assert hits[0].rule_id == "keyword-secret"

    def test_all_quarantined(self):
        scanner = _HitOnKeyword()
        paths = ["x.md"]
        content_map = {"x.md": "SECRET here"}
        clean, hits = _partition_by_scan(paths, content_map, scanner)
        assert clean == []
        assert len(hits) == 1

    def test_empty_paths(self):
        clean, hits = _partition_by_scan([], {}, NullScanner())
        assert clean == []
        assert hits == []

    def test_path_missing_from_content_map_is_skipped(self):
        clean, hits = _partition_by_scan(["ghost.md"], {}, NullScanner())
        assert clean == ["ghost.md"]
        assert hits == []


# ---------------------------------------------------------------------------
# classify_file_meta
# ---------------------------------------------------------------------------


class TestClassifyFileMeta:
    def _cfg(self, authoritative: list[str] | None = None) -> OneStopYaml:
        return OneStopYaml(authoritative=authoritative or [])

    def test_readme(self):
        fc = classify_file_meta("README.md", "# Title\nSome content.", self._cfg())
        assert fc.doc_type == DocType.README

    def test_adr_status_extracted(self):
        content = "# ADR-001\n\n## Status\n\nStatus: Accepted\n"
        fc = classify_file_meta("docs/adr/0001-decision.md", content, self._cfg())
        assert fc.doc_type == DocType.ADR
        assert fc.adr_status == AdrStatus.ACCEPTED

    def test_non_adr_has_no_adr_status(self):
        fc = classify_file_meta("docs/guide.md", "# Guide\nStatus: Accepted", self._cfg())
        assert fc.doc_type != DocType.ADR
        assert fc.adr_status is None

    def test_title_extracted(self):
        fc = classify_file_meta("docs/guide.md", "# My Great Guide\nContent.", self._cfg())
        assert fc.title == "My Great Guide"

    def test_authoritative_flag(self):
        cfg = OneStopYaml(authoritative=["docs/adr/**"])
        fc = classify_file_meta("docs/adr/0001-test.md", "# Status\nAccepted\n", cfg)
        assert fc.authoritative is True

    def test_restricted_flag(self):
        cfg = OneStopYaml(restricted=["**/internal/**"])
        fc = classify_file_meta("docs/internal/secrets.md", "content", cfg)
        assert fc.restricted is True

    def test_doc_date_extracted(self):
        content = "---\ndate: 2025-03-15\n---\n# Title"
        fc = classify_file_meta("note.md", content, self._cfg())
        assert fc.doc_date == datetime.date(2025, 3, 15)


# ---------------------------------------------------------------------------
# Mocked sync_source unit tests (no real DB)
# ---------------------------------------------------------------------------


class _MockProvider:
    """Minimal ContentProvider for mocked unit tests."""

    def __init__(self, revision: str, paths: list[str], files: dict[str, str]) -> None:
        self._rev = revision
        self._paths = paths
        self._files = files

    def current_revision(self) -> str:
        return self._rev

    def list_paths(self) -> list[str]:
        return list(self._paths)

    def read_file(self, path: str) -> str | None:
        return self._files.get(path)


class _MockEmbedder:
    model_name = "mock/zero-384"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.0] * 384 for _ in texts]


def _make_source_conn(last_revision: str | None = None) -> AsyncMock:
    """Return an AsyncMock that responds correctly to _load_source queries."""
    conn = AsyncMock()
    row = {
        "id": uuid.uuid4(),
        "last_revision": last_revision,
        "space_id": uuid.uuid4(),
        "tool_id": uuid.uuid4(),
    }
    mapping_result = MagicMock()
    mapping_result.mappings.return_value.fetchone.return_value = row
    conn.execute.return_value = mapping_result
    return conn


class TestSyncSourceMocked:
    """Mocked-connection unit tests for sync_source's early-exit paths."""

    async def test_skips_when_revision_unchanged(self):
        """sync_source returns source_skipped when revision already recorded."""
        conn = _make_source_conn(last_revision="abc")
        provider = _MockProvider(revision="abc", paths=[], files={})
        result = await sync_source(conn, uuid.uuid4(), provider, _MockEmbedder())
        assert result.source_skipped is True

    async def test_null_scanner_used_when_none_passed(self):
        """Passing scanner=None must not raise; NullScanner is the default."""
        conn = _make_source_conn(last_revision="same")
        provider = _MockProvider(revision="same", paths=[], files={})
        result = await sync_source(conn, uuid.uuid4(), provider, _MockEmbedder(), scanner=None)
        assert result.source_skipped is True

    async def test_source_not_found_raises(self):
        """sync_source propagates KeyError when source row is missing."""
        conn = AsyncMock()
        mapping_result = MagicMock()
        mapping_result.mappings.return_value.fetchone.return_value = None
        conn.execute.return_value = mapping_result
        with pytest.raises(KeyError):
            await sync_source(conn, uuid.uuid4(), _MockProvider("r", [], {}), _MockEmbedder())

    async def test_new_revision_no_indexable_files(self):
        """New revision with no indexable files stamps source; no file changes."""
        source_id = uuid.uuid4()
        space_id = uuid.uuid4()
        tool_id = uuid.uuid4()

        # _load_source result
        source_result = MagicMock()
        source_result.mappings.return_value.fetchone.return_value = {
            "id": source_id,
            "last_revision": None,
            "space_id": space_id,
            "tool_id": tool_id,
            "tool_name": "Bot",
        }

        # _load_existing_docs — empty iterable result
        existing_result = MagicMock()
        existing_result.__iter__ = MagicMock(return_value=iter([]))

        # _update_source_revision — don't care about return value
        update_result = MagicMock()

        conn = AsyncMock()
        conn.execute.side_effect = [source_result, existing_result, update_result]

        provider = _MockProvider(revision="rev1", paths=[], files={})
        result = await sync_source(conn, source_id, provider, _MockEmbedder())

        assert not result.source_skipped
        assert result.files_new_version == 0
        assert result.files_unchanged == 0
        assert result.chunks_inserted == 0
        assert result.files_deleted == 0

    async def test_invalid_1stop_yaml_stops_the_sync(self):
        """Defaults would drop the restricted rules, so a malformed file is an error."""
        source_id = uuid.uuid4()
        space_id = uuid.uuid4()
        tool_id = uuid.uuid4()

        source_result = MagicMock()
        source_result.mappings.return_value.fetchone.return_value = {
            "id": source_id,
            "last_revision": None,
            "space_id": space_id,
            "tool_id": tool_id,
            "tool_name": "Bot",
        }
        existing_result = MagicMock()
        existing_result.__iter__ = MagicMock(return_value=iter([]))
        update_result = MagicMock()

        conn = AsyncMock()
        conn.execute.side_effect = [source_result, existing_result, update_result]

        # Provider with a malformed 1stop.yaml and no other files
        provider = _MockProvider(
            revision="rev2",
            paths=[],
            files={"1stop.yaml": "not: valid: yaml: [[["},
        )
        with pytest.raises(ParseError):
            await sync_source(conn, source_id, provider, _MockEmbedder())


class TestPipelineHelpersMocked:
    async def test_retire_chunks_returns_retired_ids(self):
        c1, c2 = uuid.uuid4(), uuid.uuid4()
        res = MagicMock()
        res.fetchall.return_value = [(c1,), (c2,)]
        conn = AsyncMock()
        conn.execute.return_value = res

        retired = await _retire_chunks(conn, uuid.uuid4())
        assert retired == [c1, c2]
        stmt_sql = str(conn.execute.call_args.args[0])
        assert "is_active" in stmt_sql

    async def test_record_quarantine_skips_unresolved_duplicate(self):
        existing_res = MagicMock()
        existing_res.scalar_one_or_none.return_value = uuid.uuid4()
        conn = AsyncMock()
        conn.execute.return_value = existing_res

        hit = ScanHit(path="secrets.md", rule_id="aws-key", line=10)
        inserted = await _record_quarantine(conn, uuid.uuid4(), uuid.uuid4(), hit)
        assert inserted is False
        assert conn.execute.await_count == 1

    async def test_record_quarantine_inserts_when_new(self):
        existing_res = MagicMock()
        existing_res.scalar_one_or_none.return_value = None
        insert_res = MagicMock()
        conn = AsyncMock()
        conn.execute.side_effect = [existing_res, insert_res]

        hit = ScanHit(path="secrets.md", rule_id="aws-key", line=10)
        inserted = await _record_quarantine(conn, uuid.uuid4(), uuid.uuid4(), hit)
        assert inserted is True
        assert conn.execute.await_count == 2

    async def test_mark_deleted_docs_deactivates_chunks(self):
        doc_id = uuid.uuid4()
        chunk_id = uuid.uuid4()
        doc_res = MagicMock()
        doc_res.fetchall.return_value = [(doc_id,)]
        chunk_res = MagicMock()
        chunk_res.fetchall.return_value = [(chunk_id,)]
        conn = AsyncMock()
        conn.execute.side_effect = [doc_res, chunk_res]

        deleted_count, retired_ids = await _mark_deleted_docs(
            conn, uuid.uuid4(), current_paths=set(), existing_paths={"old.md"}
        )
        assert deleted_count == 1
        assert retired_ids == [chunk_id]
        assert conn.execute.await_count == 2
        chunk_sql = str(conn.execute.call_args_list[1].args[0])
        assert "chunks" in chunk_sql
        assert "is_active" in chunk_sql

    async def test_sync_source_invalidates_cache_for_deleted_chunks(self):
        source_id = uuid.uuid4()
        space_id = uuid.uuid4()
        tool_id = uuid.uuid4()
        deleted_doc_id = uuid.uuid4()
        deleted_chunk_id = uuid.uuid4()

        source_res = MagicMock()
        source_res.mappings.return_value.fetchone.return_value = {
            "id": source_id,
            "last_revision": "rev1",
            "space_id": space_id,
            "tool_id": tool_id,
            "tool_name": "Bot",
        }
        existing_row = MagicMock()
        existing_row._mapping = {
            "path": "gone.md",
            "document_id": deleted_doc_id,
            "version_id": uuid.uuid4(),
            "content_hash": "hash1",
            "source_hash": None,
            "restricted": False,
            "authoritative": False,
        }
        existing_res = MagicMock()
        existing_res.__iter__ = MagicMock(return_value=iter([existing_row]))
        del_doc_res = MagicMock()
        del_doc_res.fetchall.return_value = [(deleted_doc_id,)]
        del_chunk_res = MagicMock()
        del_chunk_res.fetchall.return_value = [(deleted_chunk_id,)]
        update_rev_res = MagicMock()

        conn = AsyncMock()
        conn.execute.side_effect = [
            source_res,
            existing_res,
            del_doc_res,
            del_chunk_res,
            update_rev_res,
        ]
        provider = _MockProvider(revision="rev2", paths=[], files={})

        with patch(
            "src.modules.ingestion.pipeline.invalidate_for_chunks",
            new_callable=AsyncMock,
            return_value=1,
        ) as mock_inv:
            result = await sync_source(conn, source_id, provider, _MockEmbedder())

        assert result.files_deleted == 1
        assert result.chunks_retired == 1
        mock_inv.assert_awaited_once_with(conn, [deleted_chunk_id])

    async def test_sync_source_invalidates_cache_for_updated_file(self):
        source_id = uuid.uuid4()
        space_id = uuid.uuid4()
        tool_id = uuid.uuid4()
        old_version_id = uuid.uuid4()
        old_chunk_id = uuid.uuid4()

        source_res = MagicMock()
        source_res.mappings.return_value.fetchone.return_value = {
            "id": source_id,
            "last_revision": "rev1",
            "space_id": space_id,
            "tool_id": tool_id,
            "tool_name": "Bot",
        }
        existing_row = MagicMock()
        existing_row._mapping = {
            "path": "guide.md",
            "document_id": uuid.uuid4(),
            "version_id": old_version_id,
            "content_hash": "different-hash",
            "source_hash": None,
            "restricted": False,
            "authoritative": False,
        }
        existing_res = MagicMock()
        existing_res.__iter__ = MagicMock(return_value=iter([existing_row]))
        upsert_doc_res = MagicMock()
        upsert_doc_res.scalar_one.return_value = uuid.uuid4()
        insert_ver_res = MagicMock()
        insert_ver_res.scalar_one.return_value = uuid.uuid4()
        set_curr_res = MagicMock()
        insert_chunks_res = MagicMock()
        retire_res = MagicMock()
        retire_res.fetchall.return_value = [(old_chunk_id,)]
        update_rev_res = MagicMock()

        conn = AsyncMock()
        conn.execute.side_effect = [
            source_res,
            existing_res,
            upsert_doc_res,
            insert_ver_res,
            set_curr_res,
            insert_chunks_res,
            retire_res,
            update_rev_res,
        ]
        provider = _MockProvider(
            revision="rev2",
            paths=["guide.md"],
            files={"guide.md": "# Guide\n\nUpdated body text."},
        )

        with patch(
            "src.modules.ingestion.pipeline.invalidate_for_chunks",
            new_callable=AsyncMock,
            return_value=1,
        ) as mock_inv:
            result = await sync_source(conn, source_id, provider, _MockEmbedder())

        assert result.files_new_version == 1
        assert result.chunks_retired == 1
        mock_inv.assert_awaited_once_with(conn, [old_chunk_id])
