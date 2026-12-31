"""Async worker loop: claims jobs, dispatches to handlers, runs the scheduler (R0.7).

Usage (in the FastAPI lifespan or a standalone process)::

    from src.modules.platform.jobs import register
    from src.modules.platform.worker import WorkerLoop

    register("weekly_sync", my_sync_handler)
    register("housekeeping", my_housekeeping_handler)

    loop = WorkerLoop(kinds=["weekly_sync", "housekeeping"])
    asyncio.create_task(loop.run_until_stopped())
    # ... later, on shutdown:
    loop.stop()

Design notes
------------
- A claim is committed before the handler starts, and the result is saved in a
  second transaction.  Other connections therefore see the job as ``running``
  and never wait for its row lock while a long sync is busy.
- While a handler runs, the worker renews the job's lock.  If the process is
  killed, the renewals stop and ``claim`` picks the job up again once the lock
  has expired.  A normal shutdown puts the job straight back in the queue.
- ``WorkerLoop`` accepts an ``engine`` for test injection.  In production
  it calls ``get_engine()`` on each iteration so the engine is never held
  across a restart.
"""

from __future__ import annotations

import asyncio
import logging
import uuid as _uuid

from sqlalchemy.ext.asyncio import AsyncEngine

from src.modules.platform.jobs import (
    _HANDLERS,
    ClaimedJob,
    claim,
    complete,
    fail,
    release,
    renew_lock,
)
from src.modules.platform.scheduler import tick

__all__ = ["WorkerLoop"]

_logger = logging.getLogger(__name__)

_MAX_ERROR_DELAY_S = 60.0


class WorkerLoop:
    """Poll for jobs, dispatch to handlers, and run the scheduler."""

    def __init__(
        self,
        kinds: list[str],
        poll_interval_s: float = 2.0,
        lock_expiry_s: int = 900,
        *,
        run_scheduler: bool = True,
        engine: AsyncEngine | None = None,
    ) -> None:
        """Configure the worker.

        Args:
            kinds: Job kinds this worker handles.
            poll_interval_s: Seconds to wait between polls when the queue
                is empty.
            lock_expiry_s: Seconds before a ``running`` job's lock is
                considered stale and re-claimable.
            run_scheduler: When ``True``, call ``scheduler.tick`` on each
                poll cycle before trying to claim a job.
            engine: Inject an ``AsyncEngine`` for tests; if ``None``, the
                production engine from ``get_engine()`` is used.
        """
        self._kinds = kinds
        self._poll_interval_s = poll_interval_s
        self._lock_expiry_s = lock_expiry_s
        self._run_scheduler = run_scheduler
        self._engine = engine
        self._worker_id = f"worker:{_uuid.uuid4()}"
        self._running = False

    async def run_once(self) -> bool:
        """Claim and execute one job; also tick the scheduler if enabled.

        Returns ``True`` if a job was processed, ``False`` if the queue
        was empty.
        """
        from src.modules.platform.db import get_engine  # noqa: PLC0415

        engine = self._engine if self._engine is not None else get_engine()
        async with engine.begin() as conn:
            if self._run_scheduler:
                await tick(conn)
            job = await claim(conn, self._worker_id, self._kinds, lock_expiry_s=self._lock_expiry_s)
            if job is None:
                return False
        await self._execute(engine, job)
        return True

    async def _execute(self, engine: AsyncEngine, job: ClaimedJob) -> None:
        """Run the handler for a claimed job and save the result."""
        error: str | None = None
        handler = _HANDLERS.get(job.kind)
        if handler is None:
            error = f"No handler registered for kind '{job.kind}'"
        else:
            renewal = asyncio.create_task(self._renew_lock(engine, job.id))
            try:
                await handler(job)
            except asyncio.CancelledError:
                async with engine.begin() as conn:
                    await release(conn, job.id)
                raise
            except Exception as exc:
                _logger.exception("worker: job %s (%s) failed", job.id, job.kind)
                error = str(exc) or type(exc).__name__
            finally:
                renewal.cancel()

        async with engine.begin() as conn:
            if error is None:
                await complete(conn, job.id)
            else:
                await fail(conn, job.id, error)

    async def _renew_lock(self, engine: AsyncEngine, job_id: _uuid.UUID) -> None:
        """Renew the job's lock until cancelled, so a long job is not claimed twice."""
        while True:
            await asyncio.sleep(self._lock_expiry_s / 3)
            try:
                async with engine.begin() as conn:
                    await renew_lock(conn, job_id, self._worker_id)
            except Exception:
                _logger.exception("worker: could not renew the lock of job %s", job_id)

    async def run_until_stopped(self) -> None:
        """Poll and dispatch indefinitely until ``stop()`` is called.

        A database error must not end the loop: nothing restarts it, so emails
        and syncs would stop until the next deploy.  It is logged and retried
        with a growing delay instead.
        """
        self._running = True
        error_delay_s = self._poll_interval_s
        while self._running:
            try:
                processed = await self.run_once()
            except Exception:
                _logger.exception("worker: poll failed; next try in %.0fs", error_delay_s)
                await asyncio.sleep(error_delay_s)
                error_delay_s = min(error_delay_s * 2, _MAX_ERROR_DELAY_S)
                continue
            error_delay_s = self._poll_interval_s
            if not processed:
                await asyncio.sleep(self._poll_interval_s)

    def stop(self) -> None:
        """Signal the loop to exit after the current iteration completes."""
        self._running = False
