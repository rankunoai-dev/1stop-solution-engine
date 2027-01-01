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
from src.integrations.security.gitleaks import GitleaksFinding
from src.modules.assistant.cache import invalidate_for_chunks
from src.modules.ingestion.chunker import Chunk, chunk_document
from src.modules.ingestion.doc_types import (
    AdrStatus,
    DocType,
    adr_status,
    classify,
    extract_date,
    extract_title,
)
from src.modules.ingestion.header import HEADER_START, add_headers
from src.modules.ingestion.onestop_yaml import OneStopYaml, ParseError
from src.modules.platform.audit import record as record_audit
from src.modules.platform.tables import (
    t_chunks,
    t_document_versions,
    t_documents,
    t_quarantine_items,
    t_sources,
    t_tools,
)

__all__ = [
    "MAX_PARALLEL_READS",
    "ContentProvider",
    "FileClassification",
    "NullScanner",
    "ScanHit",
    "SecretScanner",
    "SourceFile",
    "SyncResult",
    "classify_file_meta",
    "index_document",
    "index_stamp",
    "load_config",
    "load_source_hashes",
    "source_hashes",
    "sync_source",
]

_logger = logging.getLogger(__name__)

# Files read at the same time.  Enough to be quick, few enough for GitHub.
MAX_PARALLEL_READS = 8

# Raise this when the text or the chunks of an unchanged file would come out
# differently, or when files must be scanned for secrets again: every file is
# then read once more.
_INDEX_FORMAT = "2"


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass
class SourceFile:
    """A single file read from a content source."""

    path: str
    content: str


# A secret found in a file: path, rule and line, never the secret itself.
ScanHit = GitleaksFinding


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
    files_unreadable: int = 0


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
    """Abstraction over a remote document source (GitHub, Drive, etc.).

    A provider can also offer ``file_version(path)``, which lets a sync leave out
    unchanged files, ``skipped_files()``, ``web_url(path)`` and ``extra_include``.
    """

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


def load_config(provider: ContentProvider, yaml_text: str | None) -> OneStopYaml:
    """Return the settings in *yaml_text*, or the defaults for this kind of source.

    Raises:
        ParseError: if the file is invalid.  Falling back to the defaults would drop
            every "restricted" rule and show private documents to staff.
    """
    cfg = OneStopYaml.from_text(yaml_text) if yaml_text else OneStopYaml()
    extra: Sequence[str] = getattr(provider, "extra_include", ())
    if extra and "include" not in cfg.model_fields_set:
        cfg = cfg.model_copy(update={"include": [*cfg.include, *extra]})
    return cfg


def index_stamp(tool_name: str) -> str:
    """Return a mark for how documents are indexed now; the tool name is in every chunk."""
    return _content_hash(f"{_INDEX_FORMAT}|{tool_name}")[:8]


def source_hashes(provider: ContentProvider, paths: list[str], stamp: str) -> dict[str, str]:
    """Return ``{path: stamp and version}`` for the files whose version is known."""
    file_version = getattr(provider, "file_version", None)
    if file_version is None:
        return {}
    versions = {path: file_version(path) for path in paths}
    return {path: f"{stamp}:{version}" for path, version in versions.items() if version}


def _notice(unreadable: list[str]) -> str | None:
    """Tell the admin which documents the chatbot does not know."""
    if not unreadable:
        return None
    names = ", ".join(sorted(unreadable)[:5])
    more = f" and {len(unreadable) - 5} more" if len(unreadable) > 5 else ""
    return f"Not read: {names}{more}."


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
    A scanner with ``scan_batch`` gets all files in one call.
    """
    scan_batch = getattr(scanner, "scan_batch", None)
    if callable(scan_batch):
        batch_hits = cast(list[ScanHit], scan_batch({p: content_map.get(p, "") for p in paths}))
        dirty = {hit.path for hit in batch_hits}
        return [p for p in paths if p not in dirty], batch_hits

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
    """Load a source row and the name of its tool; raises ``KeyError`` if not found."""
    result = await conn.execute(
        sa.select(t_sources, t_tools.c.name.label("tool_name"))
        .join(t_tools, t_tools.c.id == t_sources.c.tool_id)
        .where(t_sources.c.id == source_id)
    )
    row = result.mappings().fetchone()
    if row is None:
        raise KeyError(f"Source {source_id} not found")
    return dict(row)


async def _load_existing_docs(conn: AsyncConnection, source_id: uuid.UUID) -> dict[str, Any]:
    """Return {path: {document_id, version_id, flags, content_hash}} for the source."""
    stmt = (
        sa.select(
            t_documents.c.path,
            t_documents.c.id.label("document_id"),
            t_documents.c.current_version_id.label("version_id"),
            t_documents.c.restricted,
            t_documents.c.authoritative,
            t_documents.c.source_hash,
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


async def load_source_hashes(conn: AsyncConnection, source_id: uuid.UUID) -> dict[str, str | None]:
    """Return ``{path: source_hash}`` for the current documents of a source."""
    rows = await conn.execute(
        sa.select(t_documents.c.path, t_documents.c.source_hash).where(
            t_documents.c.source_id == source_id, t_documents.c.is_deleted.is_(False)
        )
    )
    return {row.path: row.source_hash for row in rows}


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


async def _store_source_hash(conn: AsyncConnection, document_id: uuid.UUID, value: str) -> None:
    """Remember which version of the file was read, so the next sync can leave it out."""
    await conn.execute(
        sa.update(t_documents).where(t_documents.c.id == document_id).values(source_hash=value)
    )


async def _store_urls(
    conn: AsyncConnection, source_id: uuid.UUID, provider: ContentProvider, paths: list[str]
) -> None:
    """Save where each document can be opened, also for documents that did not change."""
    web_url = getattr(provider, "web_url", None)
    if web_url is None:
        return
    for path in paths:
        url = web_url(path)
        await conn.execute(
            sa.update(t_documents)
            .where(
                t_documents.c.source_id == source_id,
                t_documents.c.path == path,
                t_documents.c.url.is_distinct_from(url),
            )
            .values(url=url)
        )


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


def _chunks(content: str, tool_name: str, path: str, meta: FileClassification) -> list[Chunk]:
    """Split *content* and put the header line on every chunk."""
    return add_headers(
        chunk_document(content, meta.doc_type),
        tool=tool_name,
        document=meta.title or path,
        doc_type=meta.doc_type,
        updated=meta.doc_date,
    )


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


async def _apply_flags(
    conn: AsyncConnection, document_id: uuid.UUID, flags: dict[str, bool]
) -> list[uuid.UUID]:
    """Copy the access flags onto an unchanged document; return its chunk ids."""
    await conn.execute(
        sa.update(t_documents)
        .where(t_documents.c.id == document_id)
        .values(**flags, updated_at=sa.text("now()"))
    )
    result = await conn.execute(
        sa.update(t_chunks)
        .where(
            t_chunks.c.document_version_id.in_(
                sa.select(t_document_versions.c.id).where(
                    t_document_versions.c.document_id == document_id
                )
            )
        )
        .values(**flags)
        .returning(t_chunks.c.id)
    )
    return [cast(uuid.UUID, row[0]) for row in result.fetchall()]


async def index_document(conn: AsyncConnection, document_id: uuid.UUID, embedder: Embedder) -> int:
    """Chunk and embed the current version of a stored document.

    For documents written by the app itself (tool cards, handover FAQs), which
    have no repository to sync from.  Safe to run again: chunks of older
    versions are retired and an already indexed version is left alone.

    Returns:
        Number of chunks inserted.
    """
    result = await conn.execute(
        sa.select(t_documents, t_document_versions.c.raw_content, t_tools.c.name.label("tool_name"))
        .join(t_document_versions, t_document_versions.c.id == t_documents.c.current_version_id)
        .join(t_tools, t_tools.c.id == t_documents.c.tool_id)
        .where(t_documents.c.id == document_id, t_documents.c.is_deleted.is_(False))
        .with_for_update(of=t_documents)
    )
    doc = result.mappings().fetchone()
    if doc is None:
        return 0
    version_id: uuid.UUID = doc["current_version_id"]

    active = await conn.execute(
        sa.select(
            t_chunks.c.document_version_id,
            sa.func.bool_and(t_chunks.c.text.startswith(HEADER_START)),
        )
        .join(t_document_versions, t_document_versions.c.id == t_chunks.c.document_version_id)
        .where(t_document_versions.c.document_id == document_id, t_chunks.c.is_active.is_(True))
        .group_by(t_chunks.c.document_version_id)
    )
    active_versions = {cast(uuid.UUID, row[0]): bool(row[1]) for row in active.fetchall()}

    retired: list[uuid.UUID] = []
    # Chunks from before the header line was added are replaced as well.
    up_to_date = active_versions.get(version_id, False)
    for old_version_id in active_versions:
        if old_version_id != version_id or not up_to_date:
            retired.extend(await _retire_chunks(conn, old_version_id))

    inserted = 0
    if not up_to_date:
        meta = FileClassification(
            doc_type=DocType(doc["doc_type"]),
            adr_status=None,
            title=doc["title"],
            doc_date=doc["doc_date"],
            authoritative=doc["authoritative"],
            restricted=doc["restricted"],
        )
        chunks = _chunks(doc["raw_content"], doc["tool_name"], doc["path"], meta)
        vectors = await asyncio.to_thread(embedder.embed, [c.text for c in chunks])
        inserted = await _insert_chunks(
            conn,
            doc["space_id"],
            doc["tool_id"],
            version_id,
            chunks,
            vectors,
            embedder.model_name,
            meta,
        )

    if retired:
        await invalidate_for_chunks(conn, retired)
    return inserted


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
    conn: AsyncConnection,
    source_id: uuid.UUID,
    revision: str,
    cfg: OneStopYaml,
    notice: str | None,
) -> None:
    """Stamp *revision*, the time, the settings and *notice* onto the source row."""
    await conn.execute(
        sa.update(t_sources)
        .where(t_sources.c.id == source_id)
        .values(
            last_revision=revision,
            last_synced_at=datetime.now(UTC),
            status="active",
            status_detail=notice,
            onestop_yaml=cfg.model_dump(),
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
      4. Fetch the files that changed, secret-scan, quarantine hits.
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
    try:
        cfg = load_config(provider, yaml_text)
    except ParseError:
        _logger.error("source %s: invalid 1stop.yaml; sync stopped", source_id)
        raise

    # Step 3 — path list, and what is stored already
    all_paths = await asyncio.to_thread(provider.list_paths)
    indexable = _select_indexable(all_paths, cfg)
    existing = await _load_existing_docs(conn, source_id)
    stamp = index_stamp(source["tool_name"])
    hashes = await asyncio.to_thread(source_hashes, provider, indexable, stamp)
    kept = [
        path
        for path in indexable
        if path in hashes and existing.get(path, {}).get("source_hash") == hashes[path]
    ]

    # Step 4 — fetch the other files, a few at a time
    gate = asyncio.Semaphore(MAX_PARALLEL_READS)

    async def _read(path: str) -> str | None:
        async with gate:
            return await asyncio.to_thread(provider.read_file, path)

    to_read = sorted(set(indexable) - set(kept))
    texts = await asyncio.gather(*(_read(path) for path in to_read))
    content_map = {path: text for path, text in zip(to_read, texts, strict=True) if text}
    skipped: dict[str, str] = getattr(provider, "skipped_files", dict)()
    unreadable = [f"{p} ({why})" for p, why in skipped.items() if not cfg.is_excluded(p)]
    unreadable += [f"{p} (no readable text)" for p in to_read if p not in content_map]

    # Step 4b — secret gate
    # In a thread: gitleaks runs as a separate process and would block the API.
    clean_paths, scan_hits = await asyncio.to_thread(
        _partition_by_scan, list(content_map), content_map, scanner
    )
    for hit in scan_hits:
        await _record_quarantine(conn, space_id, source_id, hit)
    if scan_hits:
        await record_audit(
            conn,
            action="ingestion.quarantined",
            target=f"source:{source_id}",
            detail={
                "count": len(scan_hits),
                "files": sorted({hit.path for hit in scan_hits}),
                "rules": sorted({hit.rule_id for hit in scan_hits}),
            },
        )

    # Step 5 — store what changed
    result = SyncResult(files_quarantined=len(scan_hits), files_unreadable=len(unreadable))
    retired_chunk_ids: list[uuid.UUID] = []
    reflagged_chunk_ids: list[uuid.UUID] = []
    changed: list[tuple[str, FileClassification, list[Any]]] = []
    unchanged = list(kept)

    for path in clean_paths:
        content = content_map[path]
        entry = existing.get(path)
        if (
            entry
            and entry["content_hash"] == _content_hash(content)
            and (entry["source_hash"] or "").startswith(f"{stamp}:")
        ):
            unchanged.append(path)
            await _store_source_hash(conn, entry["document_id"], hashes.get(path, f"{stamp}:"))
            continue
        meta = classify_file_meta(path, content, cfg)
        changed.append((path, meta, _chunks(content, source["tool_name"], path, meta)))

    for path in unchanged:
        # 1stop.yaml can change a file's flags without touching the file.
        entry = existing[path]
        flags = {
            "restricted": cfg.is_restricted(path),
            "authoritative": cfg.is_authoritative(path),
        }
        if any(entry[name] != value for name, value in flags.items()):
            reflagged_chunk_ids.extend(await _apply_flags(conn, entry["document_id"], flags))
    result.files_unchanged = len(unchanged)

    # One embedding call for all changed files is much faster than one per file.
    all_texts = [chunk.text for _, _, chunks in changed for chunk in chunks]
    all_vectors = await asyncio.to_thread(embedder.embed, all_texts) if all_texts else []
    next_vector = 0

    for path, meta, raw_chunks in changed:
        vectors = all_vectors[next_vector : next_vector + len(raw_chunks)]
        next_vector += len(raw_chunks)
        content = content_map[path]
        existing_entry = existing.get(path)
        doc_id = await _upsert_document(conn, source_id, space_id, tool_id, path, meta)
        version_id = await _insert_version(
            conn, doc_id, current_rev, _content_hash(content), content
        )

        # Point the document at the new version immediately so it is queryable
        await conn.execute(
            sa.update(t_documents)
            .where(t_documents.c.id == doc_id)
            .values(
                current_version_id=version_id,
                source_hash=hashes.get(path, f"{stamp}:"),
                updated_at=sa.text("now()"),
            )
        )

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

    current_paths = [*kept, *clean_paths]
    await _store_urls(conn, source_id, provider, current_paths)

    # Step 6 — mark deleted and deactivate their chunks
    n_deleted, deleted_chunk_ids = await _mark_deleted_docs(
        conn, source_id, set(current_paths), set(existing.keys())
    )
    result.files_deleted = n_deleted
    retired_chunk_ids.extend(deleted_chunk_ids)
    result.chunks_retired += len(deleted_chunk_ids)

    # Step 6b — invalidate cached answers built from retired or re-flagged chunks
    stale_chunk_ids = retired_chunk_ids + reflagged_chunk_ids
    if stale_chunk_ids:
        await invalidate_for_chunks(conn, stale_chunk_ids)

    # Step 7 — stamp source
    await _update_source_revision(conn, source_id, current_rev, cfg, _notice(unreadable))
    if cfg.stable is not None:
        await conn.execute(
            sa.update(t_tools)
            .where(t_tools.c.id == tool_id)
            .values(is_stable=cfg.stable, updated_at=sa.text("now()"))
        )

    return result
