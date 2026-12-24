"""Anthropic Messages API streaming adapter (ADR 0008).

Uses ``httpx`` directly over the Anthropic REST SSE API so no extra SDK
dependency is required.  Usage counts are isolated per async task with a
``ContextVar`` and priced via :func:`src.integrations.llm.pricing.cost_usd`.
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from src.core.errors import IntegrationError
from src.integrations.llm._errors import raise_for_api_error
from src.integrations.llm.base import Delta, Message, Usage
from src.integrations.llm.pricing import cost_usd

__all__ = ["ANTHROPIC_BASE_URL", "ANTHROPIC_VERSION", "AnthropicAdapter"]

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"


class AnthropicAdapter:
    """Streaming adapter for Anthropic's ``/v1/messages`` endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = ANTHROPIC_BASE_URL,
        timeout_s: float = 60.0,
    ) -> None:
        """Configure the Anthropic adapter without opening a network connection."""
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._usage_counts: contextvars.ContextVar[tuple[int, int]] = contextvars.ContextVar(
            f"anthropic_usage_{id(self)}",
            default=(0, 0),
        )
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=10.0))

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    def _build_payload(
        self,
        messages: list[Message],
        *,
        max_tokens: int,
    ) -> dict[str, Any]:
        system_parts = [m.content for m in messages if m.role == "system"]
        chat_messages = [
            {"role": m.role, "content": m.content} for m in messages if m.role != "system"
        ]
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_tokens,
            "stream": True,
            "messages": chat_messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        return payload

    async def stream(
        self,
        messages: list[Message],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> AsyncGenerator[Delta, None]:
        """Yield streamed text deltas from Anthropic Messages SSE.

        *temperature* is accepted for the shared interface but not sent: current
        Claude models answer 400 to anything but the default.
        """
        _ = temperature
        url = f"{self._base_url}/v1/messages"
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        payload = self._build_payload(messages, max_tokens=max_tokens)
        in_tokens = 0
        out_tokens = 0
        self._usage_counts.set((0, 0))

        try:
            async with self._client.stream("POST", url, headers=headers, json=payload) as resp:
                await raise_for_api_error("anthropic", resp)
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    raw = line[6:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        event: dict[str, Any] = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise IntegrationError("anthropic", f"JSON decode error: {exc}") from exc

                    etype = event.get("type")
                    if etype == "message_start":
                        usage = (event.get("message") or {}).get("usage") or {}
                        in_tokens = int(usage.get("input_tokens") or 0)
                    elif etype == "content_block_delta":
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta":
                            text = str(delta.get("text") or "")
                            if text:
                                yield Delta(text=text)
                    elif etype == "message_delta":
                        usage = event.get("usage") or {}
                        if "output_tokens" in usage:
                            out_tokens = int(usage.get("output_tokens") or 0)
                    elif etype == "error":
                        err = event.get("error") or {}
                        msg = str(err.get("message") or "Anthropic stream error")
                        raise IntegrationError("anthropic", msg)
        except httpx.HTTPError as exc:
            raise IntegrationError("anthropic", str(exc)) from exc
        finally:
            self._usage_counts.set((in_tokens, out_tokens))

    async def count_tokens(self, messages: list[Message]) -> int:
        """Estimate input token count (~4 chars/token heuristic)."""
        total_chars = sum(len(m.content) for m in messages)
        return max(1, total_chars // 4) if total_chars else 0

    async def get_usage(self) -> Usage:
        """Return token counts and computed USD cost for the last stream."""
        in_tokens, out_tokens = self._usage_counts.get()
        return Usage(
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cost_usd=cost_usd("anthropic", self._model, in_tokens, out_tokens),
        )
