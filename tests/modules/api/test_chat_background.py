"""An answer is finished and saved even when the reader closes the page."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

from src.modules.api import routes_chat


async def test_answer_finishes_after_the_reader_leaves() -> None:
    finished = asyncio.Event()

    async def _answer() -> AsyncGenerator[str, None]:
        yield "first"
        await asyncio.sleep(0.01)
        yield "second"
        finished.set()

    stream = routes_chat._finish_in_background(_answer())
    assert await anext(stream) == "first"
    await stream.aclose()
    await routes_chat.finish_running_answers()

    assert finished.is_set()
    assert not routes_chat._running_answers


async def test_a_crash_is_reported_to_the_reader() -> None:
    async def _answer() -> AsyncGenerator[str, None]:
        yield "first"
        raise RuntimeError("secret detail")

    events = [e async for e in routes_chat._finish_in_background(_answer())]
    assert events[0] == "first"
    assert '"error"' in events[1]
    assert "secret detail" not in events[1]


async def test_shutdown_stops_an_answer_that_hangs() -> None:
    async def _answer() -> AsyncGenerator[str, None]:
        yield "first"
        await asyncio.sleep(60)

    stream = routes_chat._finish_in_background(_answer())
    assert await anext(stream) == "first"
    await routes_chat.finish_running_answers(timeout_s=0.01)
    await stream.aclose()
    assert not routes_chat._running_answers
