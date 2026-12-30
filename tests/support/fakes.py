"""A fake embedding model and a fake AI for the agent tests."""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import AsyncGenerator, Sequence
from decimal import Decimal
from typing import Any

from src.integrations.llm.base import Delta, Message, Usage


class WordEmbedder:
    """Turns a text into a vector of its words, so shared words mean closeness."""

    model_name = "fake-words"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * 384
            for word in re.findall(r"[a-z]+", text.lower()):
                vector[zlib.crc32(word.encode()) % 384] += 1.0
            size = sum(v * v for v in vector) ** 0.5 or 1.0
            vectors.append([v / size for v in vector])
        return vectors


class ScriptedLLM:
    """Gives the next prepared reply for each role and remembers what it was asked.

    The role is a word from the first line of the system prompt, such as "agent".  A reviewer
    without prepared replies finds nothing wrong and is not remembered.
    """

    def __init__(self, **replies: list[Any]) -> None:
        self._replies = {role: list(items) for role, items in replies.items()}
        self.asked: list[tuple[str, str]] = []
        self.temperatures: list[float] = []

    @property
    def roles(self) -> list[str]:
        return [role for role, _ in self.asked]

    async def count_tokens(self, messages: list[Message]) -> int:
        return 100

    async def stream(self, messages: list[Message], **options: Any) -> AsyncGenerator[Delta, None]:
        self.temperatures.append(options["temperature"])
        first_line = messages[0].content.splitlines()[0].lower()
        if "reviewer" in first_line and "reviewer" not in self._replies:
            yield Delta(text='{"problems": []}')
            return
        role = next(r for r in self._replies if r in first_line)
        self.asked.append((role, messages[-1].content))
        reply = self._replies[role].pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        yield Delta(text=text[:20])
        yield Delta(text=text[20:])

    async def get_usage(self) -> Usage:
        return Usage(input_tokens=100, output_tokens=50, cost_usd=Decimal("0.001"))
