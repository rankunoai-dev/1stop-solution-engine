"""Housekeeping job handler (D-23, R-25).

Runs daily (seeded in migration 0001):
  - Nullifies message content older than 180 days (content retention D-23).
  - The query itself keeps the Supabase project alive (R-25).
"""

from __future__ import annotations

import logging

import sqlalchemy as sa

from src.modules.platform import jobs
from src.modules.platform.db import transaction
from src.modules.platform.tables import t_messages

__all__ = [
    "CONTENT_RETENTION_DAYS",
    "HOUSEKEEPING_KIND",
    "register_handlers",
]

_logger = logging.getLogger(__name__)

HOUSEKEEPING_KIND: str = "housekeeping"
CONTENT_RETENTION_DAYS: int = 180


async def _handle_housekeeping(job: jobs.ClaimedJob) -> None:
    """Nullify old message content and keep the DB alive.

    Runs inside its own transaction to ensure atomicity.  The ``job``
    argument is unused but required by the handler signature.

    Args:
        job: The claimed job (payload is ignored for this kind).
    """
    _ = job  # no payload needed
    async with transaction() as conn:
        result = await conn.execute(
            sa.update(t_messages)
            .where(
                t_messages.c.content.is_not(None),
                t_messages.c.created_at
                < sa.text(f"now() - interval '{CONTENT_RETENTION_DAYS} days'"),
            )
            .values(content=None)
        )
        _logger.info(
            "housekeeping: nullified content on %d messages",
            result.rowcount,
        )


def register_handlers() -> None:
    """Register the housekeeping handler with the job dispatcher.

    Call this at worker startup before the worker loop begins polling.
    """
    jobs.register(HOUSEKEEPING_KIND, _handle_housekeeping)
