"""Ingestion job handler and schedule registration (R1.8).

The worker picks up ``ingestion.sync_source`` jobs whose payload carries
``source_id``.  The ContentProvider factory is not wired until R1.3 (GitHub)
and R1.4 (Drive); until then the handler raises ``NotImplementedError`` for
unsupported source kinds.

Usage::

    from src.modules.ingestion.sync import register_handlers
    register_handlers()  # called at worker startup
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform import jobs
from src.modules.platform.tables import t_sources

__all__ = [
    "SYNC_SOURCE_KIND",
    "enqueue_sync_source",
    "register_handlers",
]

SYNC_SOURCE_KIND = "ingestion.sync_source"

_logger = logging.getLogger(__name__)


async def enqueue_sync_source(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    *,
    run_after: sa.DateTime | None = None,
) -> uuid.UUID:
    """Enqueue a sync job for *source_id* and return the job id."""
    kwargs: dict[str, Any] = {}
    if run_after is not None:
        kwargs["run_after"] = run_after
    return await jobs.enqueue(
        conn,
        SYNC_SOURCE_KIND,
        {"source_id": str(source_id)},
        idempotency_key=f"sync:{source_id}",
        **kwargs,
    )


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
        kind = source["kind"]

        if kind == "github_repo":
            await _sync_github(conn, source_id, dict(source))
        else:
            raise NotImplementedError(f"ContentProvider for kind={kind!r} not implemented")


async def _sync_github(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    source: dict[str, Any],
) -> None:
    """Wire GitHubContentProvider + Gitleaks secret scanner and run pipeline."""
    from src.core.config import Environment  # noqa: PLC0415
    from src.integrations.embeddings.fastembed_local import FastEmbedLocal  # noqa: PLC0415
    from src.integrations.github.client import GitHubContentProvider  # noqa: PLC0415
    from src.integrations.security.gitleaks import GitleaksRunner  # noqa: PLC0415
    from src.modules.ingestion.pipeline import ScanHit, sync_source  # noqa: PLC0415
    from src.modules.platform.settings import get_onestop_settings  # noqa: PLC0415

    settings = get_onestop_settings()
    if settings.github_token is None:
        _logger.error("GITHUB_TOKEN not configured; cannot sync source %s", source_id)
        return

    locator: dict[str, Any] = source.get("locator") or {}
    repo: str | None = locator.get("repo")
    if not repo:
        _logger.error("source %s locator missing 'repo' key: %r", source_id, locator)
        return

    class _GitleaksScanner:
        """Adapt GitleaksRunner findings to the ingestion ScanHit contract."""

        def __init__(self, runner: GitleaksRunner) -> None:
            self._runner = runner

        def scan(self, path: str, content: str) -> list[ScanHit]:
            return [
                ScanHit(path=f.path, rule_id=f.rule_id, line=f.line)
                for f in self._runner.scan(path, content)
            ]

    provider = GitHubContentProvider(
        token=settings.github_token.get_secret_value(),
        repo=repo,
        branch=locator.get("branch", "main"),
    )
    scanner = _GitleaksScanner(
        GitleaksRunner(fail_if_missing=settings.environment is Environment.PRODUCTION)
    )
    embedder = FastEmbedLocal()
    result = await sync_source(conn, source_id, provider, embedder, scanner=scanner)
    _logger.info(
        "github sync complete: source=%s new=%d unchanged=%d deleted=%d quarantined=%d",
        source_id,
        result.files_new_version,
        result.files_unchanged,
        result.files_deleted,
        result.files_quarantined,
    )


def register_handlers() -> None:
    """Register all ingestion job handlers with the job queue."""
    jobs.register(SYNC_SOURCE_KIND, _handle_sync_source)
