"""Groq streaming adapter over its OpenAI-compatible chat API (ADR 0008)."""

from __future__ import annotations

import contextvars
import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from src.core.errors import IntegrationError
from src.integrations.llm._errors import raise_for_api_error
from src.integrations.llm._stream import estimate_tokens, read_lines
from src.integrations.llm.base import Delta, Message, Usage
from src.integrations.llm.pricing import cost_usd

__all__ = ["GROQ_BASE_URL", "GroqAdapter"]

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


class GroqAdapter:
    """Streaming adapter for Groq's ``/chat/completions`` endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = GROQ_BASE_URL,
        timeout_s: float = 60.0,
    ) -> None:
        """Configure the Groq adapter without opening a network connection."""
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._usage_counts: contextvars.ContextVar[tuple[int, int]] = contextvars.ContextVar(
            f"groq_usage_{id(self)}",
            default=(0, 0),
        )
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0))

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    async def stream(
        self,
        messages: list[Message],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> AsyncGenerator[Delta, None]:
        """Yield streamed text deltas from Groq."""
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_completion_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self._model.startswith("openai/gpt-oss"):
            # These models think first, and that counts towards the output limit.
            payload["reasoning_effort"] = "low"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        self._usage_counts.set((0, 0))

        try:
            async with self._client.stream(
                "POST", f"{self._base_url}/chat/completions", headers=headers, json=payload
            ) as resp:
                await raise_for_api_error("groq", resp)
                async for line in read_lines("groq", resp):
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        chunk: dict[str, Any] = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise IntegrationError("groq", f"JSON decode error: {exc}") from exc
                    if chunk.get("error"):
                        raise IntegrationError("groq", str(chunk["error"])[:300])

                    usage = chunk.get("usage")
                    if usage:
                        self._usage_counts.set(
                            (
                                int(usage.get("prompt_tokens") or 0),
                                int(usage.get("completion_tokens") or 0),
                            )
                        )
                    for choice in chunk.get("choices") or []:
                        text = str((choice.get("delta") or {}).get("content") or "")
                        if text:
                            yield Delta(text=text)
        except httpx.HTTPError as exc:
            raise IntegrationError("groq", str(exc)) from exc

    async def count_tokens(self, messages: list[Message]) -> int:
        """Estimate the input token count."""
        return estimate_tokens(messages)

    async def get_usage(self) -> Usage:
        """Return token counts and computed USD cost for the last stream."""
        in_tokens, out_tokens = self._usage_counts.get()
        return Usage(
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cost_usd=cost_usd("groq", self._model, in_tokens, out_tokens),
        )
