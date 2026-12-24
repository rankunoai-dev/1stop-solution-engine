"""Google Gemini REST SSE streaming adapter (ADR 0008).

Uses ``httpx`` directly over ``streamGenerateContent?alt=sse`` so no extra
SDK dependency is required.  Usage counts are isolated per async task with a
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

__all__ = ["GEMINI_BASE_URL", "GeminiAdapter"]

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"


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
        """Configure the Gemini adapter without opening a network connection."""
        self._api_key = api_key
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
        """Yield streamed text deltas from Gemini SSE."""
        url = f"{self._base_url}/v1beta/models/{self._model}:streamGenerateContent"
        # The key goes in a header: httpx puts the full URL in its error messages,
        # so a key in the query string would end up in logs and llm_calls.
        params = {"alt": "sse"}
        headers = {"x-goog-api-key": self._api_key}
        payload = self._build_payload(messages, max_tokens=max_tokens, temperature=temperature)
        in_tokens = 0
        out_tokens = 0
        self._usage_counts.set((0, 0))

        try:
            async with self._client.stream(
                "POST", url, params=params, headers=headers, json=payload
            ) as resp:
                await raise_for_api_error("gemini", resp)
                async for line in resp.aiter_lines():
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
        """Estimate input token count (~4 chars/token heuristic)."""
        total_chars = sum(len(m.content) for m in messages)
        return max(1, total_chars // 4) if total_chars else 0

    async def get_usage(self) -> Usage:
        """Return token counts and computed USD cost for the last stream."""
        in_tokens, out_tokens = self._usage_counts.get()
        return Usage(
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cost_usd=cost_usd("gemini", self._model, in_tokens, out_tokens),
        )
