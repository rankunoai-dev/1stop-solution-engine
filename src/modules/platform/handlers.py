"""Built-in background job handlers and unified registration helper.

Provides handlers for:
- ``send_login_email`` — delivers 6-digit OTP login codes via Gmail SMTP.
- ``spend_alert`` — notifies active admins when LLM spend crosses a threshold.
- ``weekly_sync`` — starts a sync of the tool registry and all active repo sources.

``register_all_handlers()`` registers these handlers plus the module handlers
for ingestion sync, daily housekeeping, and weekly feedback digest so both the
API lifespan worker and the standalone ``onestop worker`` CLI share one list.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import uuid
from typing import Any

import sqlalchemy as sa

from src.integrations.email.smtp_gmail import GmailSMTPSender
from src.modules.platform import jobs, mailer
from src.modules.platform.db import transaction
from src.modules.platform.settings import OneStopSettings, get_onestop_settings
from src.modules.platform.tables import t_sources, t_users
from src.modules.platform.worker import WorkerLoop

__all__ = [
    "SEND_LOGIN_EMAIL_KIND",
    "SPEND_ALERT_KIND",
    "WEEKLY_SYNC_KIND",
    "build_worker_loops",
    "register_all_handlers",
    "register_handlers",
]

SEND_LOGIN_EMAIL_KIND = "send_login_email"
SPEND_ALERT_KIND = "spend_alert"
WEEKLY_SYNC_KIND = "weekly_sync"

# Kinds that people wait for.  They get a loop of their own, because a loop runs
# one job at a time and a long sync would hold back every login email.
_EMAIL_KINDS = frozenset({SEND_LOGIN_EMAIL_KIND, SPEND_ALERT_KIND})

# Modules with a ``register_handlers`` function.  A module that is not part of
# this build is skipped.
_HANDLER_MODULES = (
    "src.modules.ingestion.sync",
    "src.modules.ingestion.registry_sync",
    "src.modules.assistant.housekeeping",
    "src.modules.platform.feedback_digest",
)

_logger = logging.getLogger(__name__)


def _build_smtp_sender(settings: OneStopSettings) -> GmailSMTPSender | None:
    """Construct a GmailSMTPSender when SMTP credentials are configured."""
    if not settings.smtp_user or settings.smtp_password is None:
        return None
    return GmailSMTPSender(
        host=settings.smtp_host,
        port=settings.smtp_port,
        user=settings.smtp_user,
        password=settings.smtp_password.get_secret_value(),
        from_address=settings.smtp_from or settings.smtp_user,
    )


async def _handle_send_login_email(job: jobs.ClaimedJob) -> None:
    """Send a one-time login code email idempotently."""
    email = str(job.payload.get("email") or "").strip().lower()
    code = str(job.payload.get("code") or "").strip()
    if not email or not code:
        raise ValueError("send_login_email payload requires 'email' and 'code'")

    settings = get_onestop_settings()
    sender = _build_smtp_sender(settings)
    if sender is None:
        raise RuntimeError("SMTP credentials are not configured; cannot send login email")

    message = mailer.render_login_code(to=email, code=code)
    async with transaction() as conn:
        await mailer.send(
            conn,
            message,
            sender=sender,
            idempotency_key=f"login_email:{job.id}",
            template="login_code",
        )
    _logger.info("send_login_email: delivered OTP job=%s", job.id)


async def _handle_spend_alert(job: jobs.ClaimedJob) -> None:
    """Email spend threshold alerts to payload recipients or all active admins."""
    settings = get_onestop_settings()
    sender = _build_smtp_sender(settings)
    if sender is None:
        raise RuntimeError("SMTP credentials are not configured; cannot send spend alert")

    spent_usd = float(job.payload.get("spent_usd", 0.0))
    ceiling_usd = float(job.payload.get("ceiling_usd", 0.0))
    period = str(job.payload.get("period", "day"))
    explicit_to: Any = job.payload.get("to")

    async with transaction() as conn:
        recipients: list[str]
        if isinstance(explicit_to, list):
            recipients = [str(addr).strip().lower() for addr in explicit_to if str(addr).strip()]
        elif isinstance(explicit_to, str) and explicit_to.strip():
            recipients = [explicit_to.strip().lower()]
        else:
            res = await conn.execute(
                sa.select(t_users.c.email).where(
                    t_users.c.role == "admin",
                    t_users.c.is_active.is_(True),
                )
            )
            recipients = [str(row[0]).strip().lower() for row in res.fetchall() if row[0]]

        if not recipients:
            _logger.warning("spend_alert job=%s: no recipients found", job.id)
            return

        for addr in recipients:
            msg = mailer.render_spend_alert(
                to=addr,
                spent_usd=spent_usd,
                ceiling_usd=ceiling_usd,
                period=period,
            )
            await mailer.send(
                conn,
                msg,
                sender=sender,
                idempotency_key=f"spend_alert:{job.id}:{addr}",
                template="spend_alert",
            )
    _logger.info("spend_alert job=%s: notified %d recipient(s)", job.id, len(recipients))


async def _handle_weekly_sync(job: jobs.ClaimedJob) -> None:
    """Enqueue a sync of the tool registry and of every active source."""
    from src.modules.ingestion.registry_sync import enqueue_registry_sync  # noqa: PLC0415
    from src.modules.ingestion.sync import (  # noqa: PLC0415
        SYNCABLE_SOURCE_KINDS,
        enqueue_sync_source,
    )

    async with transaction() as conn:
        res = await conn.execute(
            sa.select(t_sources.c.id).where(
                t_sources.c.status == "active", t_sources.c.kind.in_(SYNCABLE_SOURCE_KINDS)
            )
        )
        source_ids = [uuid.UUID(str(row[0])) for row in res.fetchall()]
        for sid in source_ids:
            await enqueue_sync_source(conn, sid)
        await enqueue_registry_sync(conn)
    _logger.info("weekly_sync job=%s: enqueued %d source sync(s)", job.id, len(source_ids))


def register_handlers() -> None:
    """Register platform email and weekly-sync handlers."""
    jobs.register(SEND_LOGIN_EMAIL_KIND, _handle_send_login_email)
    jobs.register(SPEND_ALERT_KIND, _handle_spend_alert)
    jobs.register(WEEKLY_SYNC_KIND, _handle_weekly_sync)


def register_all_handlers() -> None:
    """Register every built-in job handler across platform, ingestion, and assistant."""
    register_handlers()
    for name in _HANDLER_MODULES:
        if importlib.util.find_spec(name) is not None:
            importlib.import_module(name).register_handlers()


def build_worker_loops(kinds: list[str] | None = None) -> list[WorkerLoop]:
    """Return one loop for emails and one for everything else.

    Call ``register_all_handlers`` first.

    Args:
        kinds: Job kinds to handle; every registered kind when ``None``.
    """
    wanted = set(jobs.registered_kinds() if kinds is None else kinds)
    groups = [sorted(wanted & _EMAIL_KINDS), sorted(wanted - _EMAIL_KINDS)]
    loops = [group for group in groups if group]
    # Only one loop needs to run the scheduler.
    return [WorkerLoop(kinds=group, run_scheduler=i == 0) for i, group in enumerate(loops)]
