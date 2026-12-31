"""Two sync jobs for one source must not run at the same time (review item C-2).

Requires a running Postgres at TEST_DATABASE_URL.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from src.modules.ingestion import sync
from src.modules.platform import db

pytestmark = pytest.mark.integration


@pytest.fixture
def use_test_engine(test_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(db, "get_engine", lambda: test_engine)


async def test_second_job_for_a_source_waits_for_the_first(use_test_engine: None) -> None:
    source = uuid.uuid4()
    events: list[str] = []

    async def first() -> None:
        async with sync._one_sync_at_a_time(source):
            events.append("first in")
            await asyncio.sleep(0.5)
            events.append("first out")

    async def second() -> None:
        await asyncio.sleep(0.1)  # start while the first one holds the lock
        async with sync._one_sync_at_a_time(source):
            events.append("second in")

    await asyncio.gather(first(), second())
    assert events == ["first in", "first out", "second in"]


async def test_different_sources_do_not_wait_for_each_other(use_test_engine: None) -> None:
    events: list[str] = []

    async def run(name: str, source: uuid.UUID) -> None:
        async with sync._one_sync_at_a_time(source):
            events.append(f"{name} in")
            await asyncio.sleep(0.3)
            events.append(f"{name} out")

    await asyncio.gather(run("a", uuid.uuid4()), run("b", uuid.uuid4()))
    assert events[:2] == ["a in", "b in"] or events[:2] == ["b in", "a in"]


async def test_lock_is_released_when_the_sync_fails(use_test_engine: None) -> None:
    source = uuid.uuid4()
    with pytest.raises(RuntimeError, match="boom"):
        async with sync._one_sync_at_a_time(source):
            raise RuntimeError("boom")

    # The next job can take the lock straight away.
    async with asyncio.timeout(5):
        async with sync._one_sync_at_a_time(source):
            pass
