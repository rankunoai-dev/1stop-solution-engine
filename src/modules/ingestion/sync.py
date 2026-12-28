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
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform import jobs
from src.modules.platform.tables import t_sources

if TYPE_CHECKING:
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
        self,
        revision: str,
        paths: list[str],
        files: dict[str, str],
        urls: dict[str, str | None] | None = None,
    ) -> None:
        self._revision = revision
        self._paths = paths
        self._files = files
        self._urls = urls or {}

    def current_revision(self) -> str:
        return self._revision

    def list_paths(self) -> list[str]:
        return list(self._paths)

    def read_file(self, path: str) -> str | None:
        return self._files.get(path)

    def web_url(self, path: str) -> str | None:
        return self._urls.get(path)


def _prefetch_provider(
    provider: Any,
    last_revision: str | None,
) -> _PrefetchedProvider | None:
    """Fetch revision and indexable files from *provider* without holding a DB tx.

    Returns ``None`` if *provider* is already at *last_revision*.
    """
    from src.modules.ingestion.onestop_yaml import OneStopYaml  # noqa: PLC0415
    from src.modules.ingestion.pipeline import MAX_PARALLEL_READS  # noqa: PLC0415

    current_rev = provider.current_revision()
    if last_revision == current_rev:
        return None

    files: dict[str, str] = {}
    yaml_text = provider.read_file("1stop.yaml")
    if yaml_text:
        files["1stop.yaml"] = yaml_text
        cfg = OneStopYaml.from_text(yaml_text)  # an invalid file stops the sync
    else:
        cfg = OneStopYaml()

    all_paths = provider.list_paths()
    indexable = [p for p in all_paths if cfg.should_index(p)]
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_READS) as pool:
        for path, text in zip(indexable, pool.map(provider.read_file, indexable), strict=True):
            if text is not None:
                files[path] = text

    urls = {path: provider.web_url(path) for path in files}
    return _PrefetchedProvider(current_rev, indexable, files, urls)


async def _handle_sync_source(job: jobs.ClaimedJob) -> None:
    """Job handler: load source, pick provider, run pipeline."""
    source_id = uuid.UUID(job.payload["source_id"])
    from src.modules.platform.db import transaction  # noqa: PLC0415

    async with transaction() as conn:
        row = await conn.execute(sa.select(t_sources).where(t_sources.c.id == source_id))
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
    """Read the documents in a Google Drive folder and run the pipeline."""
    from src.core.errors import ConfigurationError  # noqa: PLC0415
    from src.integrations.gdrive.client import GoogleDriveClient  # noqa: PLC0415
    from src.integrations.gdrive.folder import GDriveContentProvider  # noqa: PLC0415
    from src.modules.platform.settings import get_onestop_settings  # noqa: PLC0415

    settings = get_onestop_settings()
    key = settings.gdrive_service_account_json_b64
    if key is None:
        msg = "Set GDRIVE_SERVICE_ACCOUNT_JSON_B64 to read documents from Google Drive"
        raise ConfigurationError(msg)
    folder_id = (source.get("locator") or {}).get("folder_id")
    if not folder_id:
        raise ValueError(f"source {source_id} has no 'folder_id' in its locator")

    with GoogleDriveClient(key.get_secret_value()) as client:
        await _run_sync(source_id, source, GDriveContentProvider(client, folder_id), settings)


async def _run_sync(
    source_id: uuid.UUID,
    source: dict[str, Any],
    provider: ContentProvider,
    settings: OneStopSettings,
) -> None:
    """Prefetch from *provider* off-transaction, then scan, embed and store."""
    from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: PLC0415
    from src.modules.ingestion.pipeline import sync_source  # noqa: PLC0415
    from src.modules.platform.db import transaction  # noqa: PLC0415

    prefetched = await asyncio.to_thread(_prefetch_provider, provider, source.get("last_revision"))
    if prefetched is None:
        _logger.debug(
            "sync skipped: source=%s already at revision %s",
            source_id,
            source.get("last_revision"),
        )
        return

    scanner = _build_scanner(settings)
    embedder = get_embedder(settings.embedding_model)
    async with transaction() as conn:
        result = await sync_source(conn, source_id, prefetched, embedder, scanner=scanner)
    _logger.info(
        "sync complete: source=%s new=%d unchanged=%d deleted=%d quarantined=%d",
        source_id,
        result.files_new_version,
        result.files_unchanged,
        result.files_deleted,
        result.files_quarantined,
    )


def register_handlers() -> None:
    """Register all ingestion job handlers with the job queue."""
    jobs.register(SYNC_SOURCE_KIND, _handle_sync_source)
    jobs.register(INDEX_DOCUMENT_KIND, _handle_index_document)
