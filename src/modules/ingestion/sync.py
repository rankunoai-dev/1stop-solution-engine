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

    raise NotImplementedError(
        f"ContentProvider for kind={kind!r} not implemented (available in R1.3+)"
    )


def register_handlers() -> None:
    """Register all ingestion job handlers with the job queue."""
    jobs.register(SYNC_SOURCE_KIND, _handle_sync_source)
