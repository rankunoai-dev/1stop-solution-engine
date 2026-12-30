"""Google Gemini REST SSE streaming adapter (ADR 0008).

Uses ``httpx`` directly over ``streamGenerateContent?alt=sse`` so no extra
SDK dependency is required.  Usage counts are isolated per async task with a
``ContextVar`` and priced via :func:`src.integrations.llm.pricing.cost_usd`.
"""

from __future__ import annotations

import contextvars
import json
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from src.core.errors import IntegrationError, ProviderBusyError
from src.integrations.llm._errors import raise_for_api_error
from src.integrations.llm._stream import estimate_tokens, read_lines
from src.integrations.llm.base import Delta, Message, Usage
from src.integrations.llm.pricing import cost_usd

__all__ = ["GEMINI_BASE_URL", "GeminiAdapter"]

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"

_DEFAULT_REST_SECONDS = 60.0
_REFUSED_REST_SECONDS = 600.0
# When a key may be used again.  Shared by all adapters, because every chat makes its own.
_resting: dict[str, float] = {}


class GeminiAdapter:
    """Streaming adapter for Gemini's ``streamGenerateContent`` SSE endpoint."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = GEMINI_BASE_URL,
        timeout_s: float = 60.0,
    ) -> None:
        """Configure the Gemini adapter without opening a network connection.

        ``api_key`` can hold several keys with commas between them.  When the limit of one is
        used up, the next one is used.
        """
        self._api_keys = list(dict.fromkeys(k.strip() for k in api_key.split(",") if k.strip()))
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._usage_counts: contextvars.ContextVar[tuple[int, int]] = contextvars.ContextVar(
            f"gemini_usage_{id(self)}",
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
        temperature: float,
    ) -> dict[str, Any]:
        system_parts = [m.content for m in messages if m.role == "system"]
        contents: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system":
                continue
            role = "model" if m.role == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m.content}]})

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "temperature": temperature,
            },
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        return payload

    async def stream(
        self,
        messages: list[Message],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> AsyncGenerator[Delta, None]:
        """Yield streamed text deltas from Gemini SSE, with the first key that is free."""
        now = time.monotonic()
        free = [k for k in self._api_keys if _resting.get(k, 0.0) <= now]
        if not free:
            wait = min(_resting[k] for k in self._api_keys) - now
            raise ProviderBusyError("gemini", "The limit of every key is used up", wait)
        for key in free:
            started = False
            try:
                async for delta in self._stream_with(
                    key, messages, max_tokens=max_tokens, temperature=temperature
                ):
                    started = True
                    yield delta
                return
            except IntegrationError as exc:
                rest = _rest_seconds(exc)
                if started or rest is None:
                    raise
                _resting[key] = time.monotonic() + rest
                if key == free[-1]:
                    raise

    async def _stream_with(
        self, key: str, messages: list[Message], *, max_tokens: int, temperature: float
    ) -> AsyncGenerator[Delta, None]:
        url = f"{self._base_url}/v1beta/models/{self._model}:streamGenerateContent"
        # The key goes in a header: httpx puts the full URL in its error messages,
        # so a key in the query string would end up in logs and llm_calls.
        params = {"alt": "sse"}
        headers = {"x-goog-api-key": key}
        payload = self._build_payload(messages, max_tokens=max_tokens, temperature=temperature)
        in_tokens = 0
        out_tokens = 0
        self._usage_counts.set((0, 0))

        try:
            async with self._client.stream(
                "POST", url, params=params, headers=headers, json=payload
            ) as resp:
                await raise_for_api_error("gemini", resp)
                async for line in read_lines("gemini", resp):
                    if not line.startswith("data: "):
                        continue
                    raw = line[6:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        chunk: dict[str, Any] = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise IntegrationError("gemini", f"JSON decode error: {exc}") from exc

                    candidates = chunk.get("candidates") or []
                    for cand in candidates:
                        parts = ((cand or {}).get("content") or {}).get("parts") or []
                        for part in parts:
                            text = str((part or {}).get("text") or "")
                            if text:
                                yield Delta(text=text)

                    meta = chunk.get("usageMetadata") or {}
                    if "promptTokenCount" in meta:
                        in_tokens = int(meta.get("promptTokenCount") or 0)
                    if "candidatesTokenCount" in meta:
                        # Thinking tokens are billed as output but counted apart.
                        out_tokens = int(meta.get("candidatesTokenCount") or 0) + int(
                            meta.get("thoughtsTokenCount") or 0
                        )
        except httpx.HTTPError as exc:
            raise IntegrationError("gemini", str(exc)) from exc
        finally:
            self._usage_counts.set((in_tokens, out_tokens))

    async def count_tokens(self, messages: list[Message]) -> int:
        """Estimate the input token count."""
        return estimate_tokens(messages)

    async def get_usage(self) -> Usage:
        """Return token counts and computed USD cost for the last stream."""
        in_tokens, out_tokens = self._usage_counts.get()
        return Usage(
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cost_usd=cost_usd("gemini", self._model, in_tokens, out_tokens),
        )


def _rest_seconds(error: IntegrationError) -> float | None:
    """Return how long a key must rest after *error*; None if another key would not help."""
    text = str(error)
    if isinstance(error, ProviderBusyError):
        return (error.retry_after_s or _DEFAULT_REST_SECONDS) if "HTTP 429" in text else None
    if "HTTP 401" in text or "HTTP 403" in text or "API key" in text:
        return _REFUSED_REST_SECONDS
    return None
