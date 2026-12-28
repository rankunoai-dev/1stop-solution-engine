"""Shared stream reading and token estimate for the LLM adapters."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

import httpx

from src.core.errors import IntegrationError
from src.integrations.llm.base import Message

__all__ = ["estimate_tokens", "read_lines"]


async def read_lines(
    provider: str,
    response: httpx.Response,
    *,
    first_timeout_s: float = 60.0,
    next_timeout_s: float = 60.0,
) -> AsyncGenerator[str, None]:
    r"""Yield the non-empty lines of a streamed response, split only at ``\n``.

    ``response.aiter_lines()`` also splits at characters such as U+2028, which
    may stand inside a JSON string and would break it in two.

    Raises:
        IntegrationError: When the provider sends nothing for too long.
    """
    pieces = response.aiter_text()
    limit = first_timeout_s
    rest = ""
    while True:
        try:
            async with asyncio.timeout(limit):
                piece = await anext(pieces)
        except StopAsyncIteration:
            break
        except TimeoutError as exc:
            msg = f"No token received for {limit:g}s; stream timeout"
            raise IntegrationError(provider, msg) from exc
        limit = next_timeout_s
        *lines, rest = (rest + piece).split("\n")
        for line in lines:
            if line.strip():
                yield line.strip()
    if rest.strip():
        yield rest.strip()


def estimate_tokens(messages: list[Message]) -> int:
    """Estimate the input tokens, leaning high so the spend cap stays safe.

    The word count fits English; the byte count covers code and languages such
    as Hindi or Japanese, which use many more tokens per word.
    """
    return sum(
        max(len(m.content.split()) * 4 // 3, len(m.content.encode("utf-8")) // 3) for m in messages
    )
