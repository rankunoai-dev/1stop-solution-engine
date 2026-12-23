"""Transactional ingestion pipeline (R1.8, ARCHITECTURE §6.1).

Wires together the document classifier (R1.5), chunker (R1.6), and
FastEmbed embedder (R1.7) into an atomic per-file sync loop that stores
chunks in Postgres.

Protocols
---------
``ContentProvider``  — abstracts GitHub, Drive, or any other document source.
``SecretScanner``    — abstracts the secret-detection step (gitleaks in R1.4).

A ``NullScanner`` is provided for trusted or fixture-backed sources. See
ARCHITECTURE §6.1 step 4: real scanners must be wired before going to
production.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol, cast, runtime_checkable

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.embeddings.base import Embedder
from src.modules.assistant.cache import invalidate_for_chunks
from src.modules.ingestion.chunker import chunk_document
from src.modules.ingestion.doc_types import (
    AdrStatus,
    DocType,
    adr_status,
    classify,
    extract_date,
    extract_title,
)
from src.modules.ingestion.onestop_yaml import OneStopYaml, ParseError
from src.modules.platform.tables import (
    t_chunks,
    t_document_versions,
    t_documents,
    t_quarantine_items,
    t_sources,
)

__all__ = [
    "ContentProvider",
    "FileClassification",
    "NullScanner",
    "ScanHit",
    "SecretScanner",
    "SourceFile",
    "SyncResult",
    "classify_file_meta",
    "sync_source",
]

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass
class SourceFile:
    """A single file read from a content source."""

    path: str
    content: str


@dataclass(frozen=True)
class ScanHit:
    """A secret detected by the scanner in a file."""

    path: str
    rule_id: str
    line: int | None = None


@dataclass
class SyncResult:
    """Counts reported after a completed sync_source call."""

    source_skipped: bool = False
    files_unchanged: int = 0
    files_new_version: int = 0
    chunks_inserted: int = 0
    chunks_retired: int = 0
    files_quarantined: int = 0
    files_deleted: int = 0


@dataclass
class FileClassification:
    """Classification and metadata for a single repository file."""

    doc_type: DocType
    adr_status: AdrStatus | None
    title: str | None
    doc_date: date | None
    authoritative: bool
    restricted: bool


# ---------------------------------------------------------------------------
# Protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class ContentProvider(Protocol):
    """Abstraction over a remote document source (GitHub, Drive, etc.)."""

    def current_revision(self) -> str:
        """Return the HEAD revision identifier (commit SHA, Drive revision, …)."""
        ...

    def list_paths(self) -> list[str]:
        """Return all indexable paths available at the current revision."""
        ...

    def read_file(self, path: str) -> str | None:
        """Return file content, or ``None`` if the path does not exist."""
        ...


@runtime_checkable
class SecretScanner(Protocol):
    """Structural protocol for secret-detection adapters."""

    def scan(self, path: str, content: str) -> list[ScanHit]:
        """Return any detected secrets in *content*; empty list = clean."""
        ...


class NullScanner:
    """Always-clean scanner — use only for trusted or fixture-backed sources."""

    def scan(self, path: str, content: str) -> list[ScanHit]:
        """Return an empty list; this scanner never flags secrets."""
        return []


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable without a DB connection)
# ---------------------------------------------------------------------------


def _content_hash(content: str) -> str:
    """Return the SHA-256 hex digest of *content* encoded as UTF-8."""
    return hashlib.sha256(content.encode()).hexdigest()


def _select_indexable(paths: list[str], cfg: OneStopYaml) -> list[str]:
    """Filter *paths* to those that ``cfg.should_index`` accepts."""
    return [p for p in paths if cfg.should_index(p)]


def _partition_by_scan(
    paths: list[str],
    content_map: dict[str, str],
    scanner: SecretScanner,
) -> tuple[list[str], list[ScanHit]]:
    """Split *paths* into (clean, quarantine_hits) using *scanner*.

    Files with at least one hit are excluded from clean; their hits are
    accumulated in the returned list.  Files not in *content_map* are skipped.
    """
    clean: list[str] = []
    hits: list[ScanHit] = []
    for path in paths:
        content = content_map.get(path, "")
        found = scanner.scan(path, content)
        if found:
            hits.extend(found)
        else:
            clean.append(path)
    return clean, hits


def classify_file_meta(path: str, content: str, cfg: OneStopYaml) -> FileClassification:
    """Return classification and metadata for a single repository file.

    Args:
        path: Repository-relative path.
        content: Raw file content.
        cfg: Parsed ``1stop.yaml`` configuration for the source.
    """
    dt = classify(path, content)
    return FileClassification(
        doc_type=dt,
        adr_status=adr_status(content) if dt == DocType.ADR else None,
        title=extract_title(path, content),
        doc_date=extract_date(path, content),
        authoritative=cfg.is_authoritative(path),
        restricted=cfg.is_restricted(path),
    )


# ---------------------------------------------------------------------------
# Async DB helpers
# ---------------------------------------------------------------------------


async def _load_source(conn: AsyncConnection, source_id: uuid.UUID) -> dict[str, Any]:
    """Load a source row; raises ``KeyError`` if not found."""
    result = await conn.execute(sa.select(t_sources).where(t_sources.c.id == source_id))
    row = result.mappings().fetchone()
    if row is None:
        raise KeyError(f"Source {source_id} not found")
    return dict(row)


async def _load_existing_docs(conn: AsyncConnection, source_id: uuid.UUID) -> dict[str, Any]:
    """Return {path: {document_id, version_id, content_hash}} for the source."""
    stmt = (
        sa.select(
            t_documents.c.path,
            t_documents.c.id.label("document_id"),
            t_documents.c.current_version_id.label("version_id"),
            t_document_versions.c.content_hash,
        )
        .join(
            t_document_versions,
            t_documents.c.current_version_id == t_document_versions.c.id,
            isouter=True,
        )
        .where(
            t_documents.c.source_id == source_id,
            t_documents.c.is_deleted.is_(False),
        )
    )
    result = await conn.execute(stmt)
    return {row._mapping["path"]: dict(row._mapping) for row in result}


async def _upsert_document(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    path: str,
    meta: FileClassification,
) -> uuid.UUID:
    """Insert or update the document row; return the document id."""
    ins = pg_insert(t_documents).values(
        source_id=source_id,
        space_id=space_id,
        tool_id=tool_id,
        path=path,
        title=meta.title,
        doc_type=str(meta.doc_type),
        adr_status=str(meta.adr_status) if meta.adr_status else None,
        authoritative=meta.authoritative,
        restricted=meta.restricted,
        doc_date=meta.doc_date,
        is_deleted=False,
    )
    stmt = ins.on_conflict_do_update(
        index_elements=["source_id", "path"],
        set_={
            "title": ins.excluded.title,
            "doc_type": ins.excluded.doc_type,
            "adr_status": ins.excluded.adr_status,
            "authoritative": ins.excluded.authoritative,
            "restricted": ins.excluded.restricted,
            "doc_date": ins.excluded.doc_date,
            "is_deleted": False,
            "updated_at": sa.text("now()"),
        },
    ).returning(t_documents.c.id)
    result = await conn.execute(stmt)
    return cast(uuid.UUID, result.scalar_one())


async def _insert_version(
    conn: AsyncConnection,
    document_id: uuid.UUID,
    revision: str,
    content_hash: str,
    raw_content: str,
) -> uuid.UUID:
    """Insert a new document_version row and return its id."""
    stmt = (
        sa.insert(t_document_versions)
        .values(
            document_id=document_id,
            revision=revision,
            content_hash=content_hash,
            raw_content=raw_content,
            byte_size=len(raw_content.encode()),
        )
        .returning(t_document_versions.c.id)
    )
    result = await conn.execute(stmt)
    return cast(uuid.UUID, result.scalar_one())


async def _insert_chunks(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    version_id: uuid.UUID,
    chunks: Sequence[Any],
    vectors: list[list[float]],
    model_name: str,
    meta: FileClassification,
) -> int:
    """Insert all chunks for a document version; return the count inserted."""
    if not chunks:
        return 0
    rows = [
        {
            "space_id": space_id,
            "tool_id": tool_id,
            "document_version_id": version_id,
            "ordinal": chunk.ordinal,
            "heading_path": list(chunk.heading_path),
            "text": chunk.text,
            "token_count": chunk.token_count,
            "doc_type": str(meta.doc_type),
            "doc_date": meta.doc_date,
            "authoritative": meta.authoritative,
            "restricted": meta.restricted,
            "embedding": json.dumps(vec),
            "embedding_model": model_name,
        }
        for chunk, vec in zip(chunks, vectors, strict=True)
    ]
    await conn.execute(sa.insert(t_chunks), rows)
    return len(rows)


async def _retire_chunks(conn: AsyncConnection, version_id: uuid.UUID) -> list[uuid.UUID]:
    """Mark active chunks for *version_id* inactive; return retired chunk ids."""
    stmt = (
        sa.update(t_chunks)
        .where(
            t_chunks.c.document_version_id == version_id,
            t_chunks.c.is_active.is_(True),
        )
        .values(is_active=False)
        .returning(t_chunks.c.id)
    )
    result = await conn.execute(stmt)
    return [cast(uuid.UUID, row[0]) for row in result.fetchall()]


async def _record_quarantine(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    source_id: uuid.UUID,
    hit: ScanHit,
) -> bool:
    """Insert a quarantine record for *hit* unless an unresolved one already exists.

    Returns ``True`` when a new row was inserted, ``False`` when deduplicated.
    """
    existing = await conn.execute(
        sa.select(t_quarantine_items.c.id)
        .where(
            t_quarantine_items.c.source_id == source_id,
            t_quarantine_items.c.path == hit.path,
            t_quarantine_items.c.rule == hit.rule_id,
            t_quarantine_items.c.resolved_at.is_(None),
        )
        .limit(1)
    )
    if existing.scalar_one_or_none() is not None:
        return False
    await conn.execute(
        sa.insert(t_quarantine_items).values(
            space_id=space_id,
            source_id=source_id,
            path=hit.path,
            rule=hit.rule_id,
            line_number=hit.line,
        )
    )
    return True


async def _mark_deleted_docs(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    current_paths: set[str],
    existing_paths: set[str],
) -> tuple[int, list[uuid.UUID]]:
    """Mark removed documents deleted and deactivate all of their active chunks.

    Returns ``(deleted_doc_count, retired_chunk_ids)``.
    """
    deleted = existing_paths - current_paths
    if not deleted:
        return 0, []
    stmt = (
        sa.update(t_documents)
        .where(
            t_documents.c.source_id == source_id,
            t_documents.c.path.in_(deleted),
            t_documents.c.is_deleted.is_(False),
        )
        .values(is_deleted=True, updated_at=sa.text("now()"))
        .returning(t_documents.c.id)
    )
    result = await conn.execute(stmt)
    deleted_doc_ids = [cast(uuid.UUID, row[0]) for row in result.fetchall()]
    if not deleted_doc_ids:
        return 0, []

    version_ids_subq = sa.select(t_document_versions.c.id).where(
        t_document_versions.c.document_id.in_(deleted_doc_ids)
    )
    chunk_result = await conn.execute(
        sa.update(t_chunks)
        .where(
            t_chunks.c.document_version_id.in_(version_ids_subq),
            t_chunks.c.is_active.is_(True),
        )
        .values(is_active=False)
        .returning(t_chunks.c.id)
    )
    retired_ids = [cast(uuid.UUID, row[0]) for row in chunk_result.fetchall()]
    return len(deleted_doc_ids), retired_ids


async def _update_source_revision(
    conn: AsyncConnection, source_id: uuid.UUID, revision: str
) -> None:
    """Stamp *revision* and the current time onto the source row."""
    await conn.execute(
        sa.update(t_sources)
        .where(t_sources.c.id == source_id)
        .values(
            last_revision=revision,
            last_synced_at=datetime.now(UTC),
            status="active",
            status_detail=None,
        )
    )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def sync_source(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    provider: ContentProvider,
    embedder: Embedder,
    *,
    scanner: SecretScanner | None = None,
) -> SyncResult:
    """Sync a single source through the full 10-step pipeline.

    Steps (ARCHITECTURE §6.1):
      1. Load source; compare revision → skip if unchanged.
      2. Read ``1stop.yaml``.
      3. List and filter paths.
      4. Fetch content, secret-scan, quarantine hits.
      5. For each clean file: classify, diff hash, version-swap, chunk, embed.
      6. Mark deleted documents.
      7. Stamp source last_revision and last_synced_at.

    Args:
        conn:       Active async database connection.
        source_id:  Primary key of the source to sync.
        provider:   Content adapter for this source's document store.
        embedder:   Embedding model to encode chunk text.
        scanner:    Secret scanner; defaults to ``NullScanner``.

    Returns:
        A :class:`SyncResult` with per-category counts.
    """
    if scanner is None:
        scanner = NullScanner()

    # Step 1 — revision guard
    source = await _load_source(conn, source_id)
    current_rev = await asyncio.to_thread(provider.current_revision)
    if source.get("last_revision") == current_rev:
        _logger.debug("source %s already at revision %s; skipping", source_id, current_rev)
        return SyncResult(source_skipped=True)

    space_id: uuid.UUID = source["space_id"]
    tool_id: uuid.UUID = source["tool_id"]

    # Step 2 — 1stop.yaml
    yaml_text = await asyncio.to_thread(provider.read_file, "1stop.yaml")
    if yaml_text:
        try:
            cfg = OneStopYaml.from_text(yaml_text)
        except ParseError:
            _logger.warning("source %s: invalid 1stop.yaml; using defaults", source_id)
            cfg = OneStopYaml()
    else:
        cfg = OneStopYaml()

    # Step 3 — path list
    all_paths = await asyncio.to_thread(provider.list_paths)
    indexable = _select_indexable(all_paths, cfg)

    # Step 4 — fetch content
    content_map: dict[str, str] = {}
    for path in indexable:
        text = await asyncio.to_thread(provider.read_file, path)
        if text is not None:
            content_map[path] = text

    # Step 4b — secret gate
    clean_paths, scan_hits = _partition_by_scan(list(content_map), content_map, scanner)
    for hit in scan_hits:
        await _record_quarantine(conn, space_id, source_id, hit)

    # Step 5 — load existing doc state
    existing = await _load_existing_docs(conn, source_id)

    result = SyncResult(files_quarantined=len(scan_hits))
    retired_chunk_ids: list[uuid.UUID] = []

    for path in clean_paths:
        content = content_map[path]
        h = _content_hash(content)

        existing_entry = existing.get(path)
        if existing_entry and existing_entry.get("content_hash") == h:
            result.files_unchanged += 1
            continue

        meta = classify_file_meta(path, content, cfg)
        doc_id = await _upsert_document(conn, source_id, space_id, tool_id, path, meta)
        version_id = await _insert_version(conn, doc_id, current_rev, h, content)

        # Point the document at the new version immediately so it is queryable
        await conn.execute(
            sa.update(t_documents)
            .where(t_documents.c.id == doc_id)
            .values(current_version_id=version_id, updated_at=sa.text("now()"))
        )

        raw_chunks = chunk_document(content, meta.doc_type)
        chunk_texts = [c.text for c in raw_chunks]
        vectors = await asyncio.to_thread(embedder.embed, chunk_texts)

        n_inserted = await _insert_chunks(
            conn, space_id, tool_id, version_id, raw_chunks, vectors, embedder.model_name, meta
        )

        old_version_id = existing_entry["version_id"] if existing_entry else None
        if old_version_id:
            old_retired = await _retire_chunks(conn, old_version_id)
            retired_chunk_ids.extend(old_retired)
            result.chunks_retired += len(old_retired)

        result.files_new_version += 1
        result.chunks_inserted += n_inserted

    # Step 6 — mark deleted and deactivate their chunks
    n_deleted, deleted_chunk_ids = await _mark_deleted_docs(
        conn, source_id, set(clean_paths), set(existing.keys())
    )
    result.files_deleted = n_deleted
    retired_chunk_ids.extend(deleted_chunk_ids)
    result.chunks_retired += len(deleted_chunk_ids)

    # Step 6b — invalidate cached answers citing any retired chunks
    if retired_chunk_ids:
        await invalidate_for_chunks(conn, retired_chunk_ids)

    # Step 7 — stamp source
    await _update_source_revision(conn, source_id, current_rev)

    return result
