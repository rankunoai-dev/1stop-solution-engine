"""Tests for src.modules.platform.worker."""

from __future__ import annotations

import asyncio
import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from src.modules.platform.jobs import (
    ClaimedJob,
    clear_handlers,
    register,
)
from src.modules.platform.tables import t_jobs
from src.modules.platform.worker import WorkerLoop

# ---------------------------------------------------------------------------
# Unit tests (no database — behaviour tested via integration below)
# ---------------------------------------------------------------------------


class TestWorkerLoopUnit:
    def test_stop_sets_running_false(self):
        loop = WorkerLoop(["test.kind"])
        loop._running = True
        loop.stop()
        assert loop._running is False

    def test_worker_id_is_unique(self):
        w1 = WorkerLoop(["k"])
        w2 = WorkerLoop(["k"])
        assert w1._worker_id != w2._worker_id

    def test_default_lock_expiry_is_900_seconds(self):
        loop = WorkerLoop(["k"])
        assert loop._lock_expiry_s == 900

    async def test_run_until_stopped_exits_after_stop(self):
        """run_until_stopped returns when stop() is called from a task."""

        async def _stopper(wl: WorkerLoop) -> None:
            await asyncio.sleep(0.05)
            wl.stop()

        loop = WorkerLoop(["no.such.kind"], poll_interval_s=0.01, run_scheduler=False)
        # Point at a no-op engine so no real DB is needed.
        from unittest.mock import AsyncMock, MagicMock  # noqa: PLC0415

        mock_engine = MagicMock()
        conn = AsyncMock()
        conn.__aenter__ = AsyncMock(return_value=conn)
        conn.__aexit__ = AsyncMock(return_value=False)
        # run_scheduler=False so only claim() fires per iteration.
        # claim returns None → run_once returns False → sleep → repeat.
        claim_result = MagicMock()
        claim_result.mappings.return_value.fetchone.return_value = None
        conn.execute.return_value = claim_result
        mock_engine.begin.return_value = conn
        loop._engine = mock_engine

        await asyncio.gather(
            loop.run_until_stopped(),
            _stopper(loop),
        )
        assert not loop._running

    async def test_loop_survives_a_database_error(self) -> None:
        from unittest.mock import AsyncMock, patch  # noqa: PLC0415

        loop = WorkerLoop(["k"], poll_interval_s=0.01)
        calls = 0

        async def _run_once() -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ConnectionError("database restarted")
            loop.stop()
            return True

        with patch.object(loop, "run_once", AsyncMock(side_effect=_run_once)):
            await asyncio.wait_for(loop.run_until_stopped(), timeout=5)
        assert calls == 2


# ---------------------------------------------------------------------------
# Integration tests (require docker compose up -d db)
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestWorkerLoopIntegration:
    def setup_method(self) -> None:
        clear_handlers()

    def teardown_method(self) -> None:
        clear_handlers()

    async def test_run_once_processes_job(self, test_engine: AsyncEngine):
        job_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            await conn.execute(
                sa.insert(t_jobs).values(id=job_id, kind="test.worker.ok", payload={})
            )

        called: list[ClaimedJob] = []

        async def handler(job: ClaimedJob) -> None:
            called.append(job)

        register("test.worker.ok", handler)
        loop = WorkerLoop(["test.worker.ok"], run_scheduler=False, engine=test_engine)
        result = await loop.run_once()

        assert result is True
        assert len(called) == 1
        assert called[0].id == job_id

        async with test_engine.connect() as conn:
            r = await conn.execute(sa.select(t_jobs.c.status).where(t_jobs.c.id == job_id))
            assert r.scalar_one() == "succeeded"

        # Cleanup
        async with test_engine.begin() as conn:
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id == job_id))

    async def test_run_once_fails_job_on_handler_error(self, test_engine: AsyncEngine):
        job_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            await conn.execute(
                sa.insert(t_jobs).values(id=job_id, kind="test.worker.fail", payload={})
            )

        async def bad_handler(job: ClaimedJob) -> None:
            msg = "intentional test error"
            raise RuntimeError(msg)

        register("test.worker.fail", bad_handler)
        loop = WorkerLoop(["test.worker.fail"], run_scheduler=False, engine=test_engine)
        result = await loop.run_once()

        assert result is True

        async with test_engine.connect() as conn:
            r = await conn.execute(
                sa.select(t_jobs.c.status, t_jobs.c.last_error).where(t_jobs.c.id == job_id)
            )
            row = r.one()
            assert row.status == "failed"
            assert "intentional test error" in row.last_error

        async with test_engine.begin() as conn:
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id == job_id))

    async def test_run_once_returns_false_when_empty(self, test_engine: AsyncEngine):
        loop = WorkerLoop(["test.worker.empty"], run_scheduler=False, engine=test_engine)
        result = await loop.run_once()
        assert result is False

    async def test_skip_locked_two_workers_no_double_claim(self, test_engine: AsyncEngine):
        """Two concurrent workers must claim different jobs."""
        ids = [uuid.uuid4(), uuid.uuid4()]
        async with test_engine.begin() as conn:
            for jid in ids:
                await conn.execute(
                    sa.insert(t_jobs).values(id=jid, kind="test.worker.skip", payload={})
                )

        seen: list[uuid.UUID] = []

        async def handler(job: ClaimedJob) -> None:
            seen.append(job.id)

        register("test.worker.skip", handler)
        w1 = WorkerLoop(["test.worker.skip"], run_scheduler=False, engine=test_engine)
        w2 = WorkerLoop(["test.worker.skip"], run_scheduler=False, engine=test_engine)

        await asyncio.gather(w1.run_once(), w2.run_once())

        # Both jobs processed, no duplicates.
        assert len(seen) == 2
        assert seen[0] != seen[1]

        async with test_engine.begin() as conn:
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id.in_(ids)))

    async def test_login_code_is_removed_after_sending(self, test_engine: AsyncEngine):
        job_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            await conn.execute(
                sa.insert(t_jobs).values(
                    id=job_id, kind="test.worker.code", payload={"email": "a@b.c", "code": "123456"}
                )
            )
        seen: list[object] = []

        async def _handler(job: object) -> None:
            seen.append(job.payload["code"])  # type: ignore[attr-defined]

        register("test.worker.code", _handler)
        loop = WorkerLoop(["test.worker.code"], run_scheduler=False, engine=test_engine)
        assert await loop.run_once() is True
        assert seen == ["123456"]
        async with test_engine.connect() as conn:
            payload = await conn.execute(sa.select(t_jobs.c.payload).where(t_jobs.c.id == job_id))
            assert payload.scalar_one() == {"email": "a@b.c"}

    async def test_running_job_is_visible_and_does_not_block_others(
        self, test_engine: AsyncEngine
    ) -> None:
        """A second sync request used to wait until the running sync had finished."""
        from src.modules.ingestion.sync import (  # noqa: PLC0415
            SYNC_SOURCE_KIND,
            enqueue_sync_source,
        )

        source_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            job_id = await enqueue_sync_source(conn, source_id)
        seen: list[object] = []

        async def _handler(_job: ClaimedJob) -> None:
            async with test_engine.begin() as conn:
                await conn.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
                status = await conn.execute(sa.select(t_jobs.c.status).where(t_jobs.c.id == job_id))
                seen.append(status.scalar_one())
                seen.append(await enqueue_sync_source(conn, source_id))

        register(SYNC_SOURCE_KIND, _handler)
        loop = WorkerLoop([SYNC_SOURCE_KIND], run_scheduler=False, engine=test_engine)
        assert await loop.run_once() is True
        assert seen == ["running", job_id]
        async with test_engine.begin() as conn:
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id == job_id))

    async def test_shutdown_puts_the_job_back(self, test_engine: AsyncEngine) -> None:
        job_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            await conn.execute(
                sa.insert(t_jobs).values(id=job_id, kind="test.worker.stop", payload={})
            )
        started = asyncio.Event()

        async def _handler(_job: ClaimedJob) -> None:
            started.set()
            await asyncio.sleep(30)

        register("test.worker.stop", _handler)
        loop = WorkerLoop(["test.worker.stop"], run_scheduler=False, engine=test_engine)
        task = asyncio.create_task(loop.run_once())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with test_engine.begin() as conn:
            row = await conn.execute(
                sa.select(t_jobs.c.status, t_jobs.c.attempts).where(t_jobs.c.id == job_id)
            )
            assert tuple(row.one()) == ("queued", 0)
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id == job_id))

    async def test_lock_is_renewed_during_a_long_job(self, test_engine: AsyncEngine) -> None:
        job_id = uuid.uuid4()
        async with test_engine.begin() as conn:
            await conn.execute(
                sa.insert(t_jobs).values(id=job_id, kind="test.worker.long", payload={})
            )
        runs: list[uuid.UUID] = []

        async def _handler(job: ClaimedJob) -> None:
            runs.append(job.id)
            await asyncio.sleep(2.5)

        register("test.worker.long", _handler)
        first, second = (
            WorkerLoop(
                ["test.worker.long"], lock_expiry_s=1, run_scheduler=False, engine=test_engine
            )
            for _ in range(2)
        )
        task = asyncio.create_task(first.run_once())
        await asyncio.sleep(2)
        assert await second.run_once() is False
        await task
        assert runs == [job_id]
        async with test_engine.begin() as conn:
            await conn.execute(sa.delete(t_jobs).where(t_jobs.c.id == job_id))
