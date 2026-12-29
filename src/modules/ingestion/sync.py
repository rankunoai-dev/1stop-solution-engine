"""Ingestion job handler and schedule registration (R1.8).

The worker picks up ``ingestion.sync_source`` jobs whose payload carries
``source_id``.  Only the kinds in ``SYNCABLE_SOURCE_KINDS`` have a remote to
read; other kinds (tool cards and FAQs are ``manual``) are skipped.  Documents
written by the app are embedded by ``ingestion.index_document`` jobs instead.

Usage::

    from src.modules.ingestion.sync import register_handlers
    register_handlers()  # called at worker startup
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform import jobs
from src.modules.platform.tables import t_sources, t_tools

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from src.modules.ingestion.pipeline import ContentProvider, SecretScanner
    from src.modules.platform.settings import OneStopSettings

__all__ = [
    "INDEX_DOCUMENT_KIND",
    "SYNCABLE_SOURCE_KINDS",
    "SYNC_SOURCE_KIND",
    "enqueue_index_document",
    "enqueue_sync_source",
    "register_handlers",
]

SYNC_SOURCE_KIND = "ingestion.sync_source"
INDEX_DOCUMENT_KIND = "ingestion.index_document"
SYNCABLE_SOURCE_KINDS: tuple[str, ...] = ("github_repo", "drive_file")

# Reuse a sync job that has not finished; run a waiting retry straight away.
_PENDING_SYNC_SQL = sa.text(
    """
    UPDATE onestop.jobs
    SET run_after = CASE WHEN status = 'running' THEN run_after ELSE LEAST(run_after, now()) END
    WHERE id = (
        SELECT id FROM onestop.jobs
        WHERE kind = :kind
          AND payload->>'source_id' = :source_id
          AND status IN ('queued', 'failed', 'running')
        ORDER BY created_at
        LIMIT 1
    )
    RETURNING id
    """
)

_logger = logging.getLogger(__name__)


async def enqueue_sync_source(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    *,
    revision: str | None = None,
    run_after: sa.DateTime | None = None,
) -> uuid.UUID:
    """Enqueue a sync job for *source_id* and return the job id.

    When *revision* is provided, the idempotency key deduplicates repeated
    requests for that revision.  Otherwise an unfinished job for the source is
    reused, so a double click starts one sync, and a finished one never blocks
    the next request.
    """
    if revision is None and run_after is None:
        # Serialise requests for one source; released when the caller commits.
        await conn.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"sync:{source_id}"}
        )
        pending = await conn.execute(
            _PENDING_SYNC_SQL, {"kind": SYNC_SOURCE_KIND, "source_id": str(source_id)}
        )
        pending_id = pending.scalar_one_or_none()
        if pending_id is not None:
            return uuid.UUID(str(pending_id))  # type: ignore[unreachable]

    kwargs: dict[str, Any] = {}
    if run_after is not None:
        kwargs["run_after"] = run_after
    ikey = (
        f"sync:{source_id}:{revision}"
        if revision is not None
        else f"sync:{source_id}:{uuid.uuid4()}"
    )
    return await jobs.enqueue(
        conn,
        SYNC_SOURCE_KIND,
        {"source_id": str(source_id)},
        idempotency_key=ikey,
        **kwargs,
    )


async def enqueue_index_document(
    conn: AsyncConnection, document_id: uuid.UUID, version_id: uuid.UUID
) -> uuid.UUID:
    """Enqueue chunking and embedding of an app-written document version."""
    return await jobs.enqueue(
        conn,
        INDEX_DOCUMENT_KIND,
        {"document_id": str(document_id)},
        idempotency_key=f"index:{version_id}",
    )


async def _handle_index_document(job: jobs.ClaimedJob) -> None:
    """Job handler: make a published card or FAQ searchable."""
    from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: PLC0415
    from src.modules.ingestion.pipeline import index_document  # noqa: PLC0415
    from src.modules.platform.db import transaction  # noqa: PLC0415
    from src.modules.platform.settings import get_onestop_settings  # noqa: PLC0415

    document_id = uuid.UUID(job.payload["document_id"])
    embedder = get_embedder(get_onestop_settings().embedding_model)
    async with transaction() as conn:
        count = await index_document(conn, document_id, embedder)
    _logger.info("indexed document %s: %d chunk(s)", document_id, count)


class _PrefetchedProvider:
    """In-memory ContentProvider populated before opening a write transaction."""

    def __init__(
        self, provider: Any, revision: str, paths: list[str], files: dict[str, str | None]
    ) -> None:
        self._provider = provider
        self._revision = revision
        self._paths = paths
        self._files = files
        self.extra_include: tuple[str, ...] = tuple(getattr(provider, "extra_include", ()))

    def current_revision(self) -> str:
        return self._revision

    def list_paths(self) -> list[str]:
        return list(self._paths)

    def read_file(self, path: str) -> str | None:
        if path not in self._files:
            # Answering "no such file" would delete a document that still exists.
            raise RuntimeError(f"{path} was left out as unchanged, but is needed")
        return self._files[path]

    # The provider answers these from the file list that it has already loaded.
    def file_version(self, path: str) -> str | None:
        return cast(str | None, self._provider.file_version(path))

    def skipped_files(self) -> dict[str, str]:
        return cast(dict[str, str], self._provider.skipped_files())

    def web_url(self, path: str) -> str | None:
        return cast(str | None, self._provider.web_url(path))


def _prefetch_provider(
    provider: Any,
    known: dict[str, str | None],
    stamp: str,
) -> _PrefetchedProvider:
    """Fetch the changed files from *provider* without holding a DB transaction.

    Args:
        provider: The source to read.
        known: ``{path: source_hash}`` of the documents that are stored already.
        stamp: The current ``index_stamp`` of the tool.
    """
    from src.modules.ingestion.pipeline import (  # noqa: PLC0415
        MAX_PARALLEL_READS,
        load_config,
        source_hashes,
    )

    yaml_text = provider.read_file("1stop.yaml")
    cfg = load_config(provider, yaml_text)  # an invalid file stops the sync
    indexable = [p for p in provider.list_paths() if cfg.should_index(p)]
    hashes = source_hashes(provider, indexable, stamp)
    to_read = [p for p in indexable if p not in hashes or known.get(p) != hashes[p]]
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_READS) as pool:
        texts = list(pool.map(provider.read_file, to_read))
    files = {"1stop.yaml": yaml_text, **dict(zip(to_read, texts, strict=True))}
    _logger.info("reading %d of %d file(s)", len(to_read), len(indexable))
    return _PrefetchedProvider(provider, provider.current_revision(), indexable, files)


@asynccontextmanager
async def _one_sync_at_a_time(source_id: uuid.UUID) -> AsyncGenerator[None]:
    """Hold a Postgres advisory lock for *source_id* for as long as its sync runs.

    Two sync jobs for one source (a weekly run and a migration-queued run, say) would
    otherwise both read the same snapshot and both write chunks, leaving duplicates.
    The second job waits here, then reads the revision the first one stored and
    usually finds nothing to do.  The lock is a session lock, so it is released
    explicitly, and also when the connection closes if the process dies.
    """
    from src.modules.platform.db import get_engine  # noqa: PLC0415

    key = f"sync-run:{source_id}"
    async with get_engine().connect() as conn:
        await conn.execute(sa.text("SELECT pg_advisory_lock(hashtext(:k))"), {"k": key})
        try:
            yield
        finally:
            await conn.execute(sa.text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": key})


async def _handle_sync_source(job: jobs.ClaimedJob) -> None:
    """Job handler: take the source's lock, then load it and sync it."""
    source_id = uuid.UUID(job.payload["source_id"])
    async with _one_sync_at_a_time(source_id):
        await _sync_source_now(job, source_id)


async def _sync_source_now(job: jobs.ClaimedJob, source_id: uuid.UUID) -> None:
    """Load source, pick provider, run pipeline.  Call only while holding the lock."""
    from src.modules.platform.db import transaction  # noqa: PLC0415

    async with transaction() as conn:
        row = await conn.execute(
            sa.select(t_sources, t_tools.c.name.label("tool_name"))
            .outerjoin(t_tools, t_tools.c.id == t_sources.c.tool_id)
            .where(t_sources.c.id == source_id)
        )
        source = row.mappings().fetchone()
        if source is None:
            _logger.error("sync job %s: source %s not found", job.id, source_id)
            return
        source_data = dict(source)

    kind = source_data["kind"]
    if kind == "github_repo":
        await _sync_github(source_id, source_data)
    elif kind == "drive_file":
        await _sync_drive_folder(source_id, source_data)
    elif kind == "manual":
        _logger.info("sync job %s: source %s has no remote; nothing to sync", job.id, source_id)
    else:
        raise NotImplementedError(f"ContentProvider for kind={kind!r} not implemented")


def _build_scanner(settings: OneStopSettings) -> SecretScanner:
    """Return gitleaks, or the simple scanner on a machine that lacks gitleaks.

    Production always gets gitleaks, which stops the sync when it is missing.
    """
    from src.core.config import Environment  # noqa: PLC0415
    from src.integrations.security.gitleaks import GitleaksRunner  # noqa: PLC0415
    from src.integrations.security.regex_scanner import RegexSecretScanner  # noqa: PLC0415

    runner = GitleaksRunner()
    if runner.is_available() or settings.environment is Environment.PRODUCTION:
        return runner
    _logger.warning("gitleaks is not installed; using the simple secret scanner")
    return RegexSecretScanner()


async def _sync_github(
    source_id: uuid.UUID,
    source: dict[str, Any],
) -> None:
    """Read a GitHub repository and run the pipeline."""
    from src.integrations.github.client import GitHubContentProvider  # noqa: PLC0415
    from src.modules.platform.settings import get_onestop_settings  # noqa: PLC0415

    settings = get_onestop_settings()
    if settings.github_token is None:
        _logger.warning("GITHUB_TOKEN not set; source %s must be a public repo", source_id)

    locator: dict[str, Any] = source.get("locator") or {}
    repo: str | None = locator.get("repo")
    if not repo:
        msg = f"source {source_id} has no 'repo' in its locator"
        raise ValueError(msg)

    provider = GitHubContentProvider(
        token=settings.github_token.get_secret_value() if settings.github_token else None,
        repo=repo,
        branch=locator.get("branch", "main"),
    )
    await _run_sync(source_id, source, provider, settings)


async def _sync_drive_folder(source_id: uuid.UUID, source: dict[str, Any]) -> None:
    """Read a Google Drive folder, or one file, and run the pipeline."""
    from src.core.errors import ConfigurationError  # noqa: PLC0415
    from src.integrations.gdrive.client import GoogleDriveClient  # noqa: PLC0415
    from src.integrations.gdrive.folder import GDriveContentProvider  # noqa: PLC0415
    from src.modules.platform.settings import get_onestop_settings  # noqa: PLC0415

    settings = get_onestop_settings()
    key = settings.gdrive_service_account_json_b64
    if key is None:
        msg = "Set GDRIVE_SERVICE_ACCOUNT_JSON_B64 to read documents from Google Drive"
        raise ConfigurationError(msg)
    locator: dict[str, Any] = source.get("locator") or {}
    folder_id, file_id = locator.get("folder_id"), locator.get("file_id")
    if not folder_id and not file_id:
        raise ValueError(f"source {source_id} has no 'folder_id' or 'file_id' in its locator")

    with GoogleDriveClient(key.get_secret_value()) as client:
        provider = GDriveContentProvider(client, folder_id, file_id=file_id)
        await _run_sync(source_id, source, provider, settings)


async def _run_sync(
    source_id: uuid.UUID,
    source: dict[str, Any],
    provider: ContentProvider,
    settings: OneStopSettings,
) -> None:
    """Prefetch from *provider* off-transaction, then scan, embed and store."""
    from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: PLC0415
    from src.modules.ingestion.pipeline import (  # noqa: PLC0415
        index_stamp,
        load_source_hashes,
        sync_source,
    )
    from src.modules.platform.db import transaction  # noqa: PLC0415

    last_revision = source.get("last_revision")
    if await asyncio.to_thread(provider.current_revision) == last_revision:
        _logger.debug("sync skipped: source=%s already at revision %s", source_id, last_revision)
        return
    async with transaction() as conn:
        known = await load_source_hashes(conn, source_id)
    prefetched = await asyncio.to_thread(
        _prefetch_provider, provider, known, index_stamp(source["tool_name"])
    )

    scanner = _build_scanner(settings)
    embedder = get_embedder(settings.embedding_model)
    async with transaction() as conn:
        result = await sync_source(conn, source_id, prefetched, embedder, scanner=scanner)
    _logger.info(
        "sync complete: source=%s new=%d unchanged=%d deleted=%d quarantined=%d unreadable=%d",
        source_id,
        result.files_new_version,
        result.files_unchanged,
        result.files_deleted,
        result.files_quarantined,
        result.files_unreadable,
    )


def register_handlers() -> None:
    """Register all ingestion job handlers with the job queue."""
    jobs.register(SYNC_SOURCE_KIND, _handle_sync_source)
    jobs.register(INDEX_DOCUMENT_KIND, _handle_index_document)
