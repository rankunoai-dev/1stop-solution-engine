"""Housekeeping job handler (D-23, R-25).

Runs daily (seeded in migration 0001):
  - Nullifies message content older than 180 days (content retention D-23), and
    what the agent saved with it: plans, prompts, activity and failures.
  - The query itself keeps the Supabase project alive (R-25).
"""

from __future__ import annotations

import logging

import sqlalchemy as sa

from src.modules.platform import jobs
from src.modules.platform.db import transaction
from src.modules.platform.tables import t_feedback, t_messages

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
        cutoff = sa.text(f"now() - interval '{CONTENT_RETENTION_DAYS} days'")
        msg_result = await conn.execute(
            sa.update(t_messages)
            .where(
                sa.or_(t_messages.c.content.is_not(None), t_messages.c.details.is_not(None)),
                t_messages.c.created_at < cutoff,
            )
            .values(content=None, details=sa.null())
        )
        fb_result = await conn.execute(
            sa.update(t_feedback)
            .where(
                sa.or_(
                    t_feedback.c.question_text.is_not(None),
                    t_feedback.c.answer_text.is_not(None),
                ),
                t_feedback.c.created_at < cutoff,
            )
            .values(question_text=None, answer_text=None)
        )
        # Login codes must not stay readable in the job table.
        await conn.execute(
            sa.text(
                "UPDATE onestop.jobs SET payload = payload - 'code'"
                " WHERE kind = 'send_login_email' AND payload ? 'code'"
                "   AND created_at < now() - interval '1 hour'"
            )
        )
        _logger.info(
            "housekeeping: nullified content on %d messages and %d feedback snapshots",
            msg_result.rowcount,
            fb_result.rowcount,
        )


def register_handlers() -> None:
    """Register the housekeeping handler with the job dispatcher.

    Call this at worker startup before the worker loop begins polling.
    """
    jobs.register(HOUSEKEEPING_KIND, _handle_housekeeping)
