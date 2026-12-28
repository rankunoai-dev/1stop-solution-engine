"""Unit tests for GroqAdapter and the shared stream reader."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from decimal import Decimal
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from pydantic import SecretStr

from src.core.errors import ConfigurationError, IntegrationError, ProviderBusyError
from src.integrations.llm._stream import estimate_tokens
from src.integrations.llm.base import LLMProvider, Message
from src.integrations.llm.groq_adapter import GROQ_BASE_URL, GroqAdapter
from src.modules.assistant.answer import _build_provider, _failure_event
from src.modules.platform.settings import LLMProvider as SettingsProvider

_URL = f"{GROQ_BASE_URL}/chat/completions"
_HI = [Message(role="user", content="Hi")]


def _content(text: str) -> bytes:
    event = {"choices": [{"delta": {"content": text}}]}
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


class _Bytes(httpx.AsyncByteStream):
    """Sends the body one byte at a time, like a very slow network."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i in range(len(self._body)):
            yield self._body[i : i + 1]


@respx.mock
async def test_streams_text_and_computes_cost() -> None:
    usage = b'data: {"choices":[],"usage":{"prompt_tokens":1000000,"completion_tokens":1000000}}'
    # U+2028 counts as a line break for str.splitlines but not for JSON.
    body = _content("नमस्ते ") + _content("a\u2028b") + usage + b"\n\ndata: [DONE]\n\n"
    route = respx.post(_URL).mock(return_value=httpx.Response(200, stream=_Bytes(body)))
    adapter = GroqAdapter(api_key="gsk-test", model="openai/gpt-oss-20b")
    assert isinstance(adapter, LLMProvider)

    text = "".join([d.text async for d in adapter.stream(_HI, max_tokens=600)])
    result = await adapter.get_usage()
    await adapter.aclose()

    assert text == "नमस्ते a\u2028b"
    assert (result.input_tokens, result.output_tokens) == (1_000_000, 1_000_000)
    assert result.cost_usd == Decimal("0.53")
    sent = json.loads(route.calls[0].request.content)
    assert sent["max_completion_tokens"] == 600
    assert route.calls[0].request.headers["Authorization"] == "Bearer gsk-test"


@respx.mock
@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(401, json={"error": {"message": "Invalid API Key"}}), "Invalid API Key"),
        (httpx.Response(200, text="data: {bad\n\n"), "JSON decode"),
        (httpx.Response(200, text='data: {"error":{"message":"overloaded"}}\n'), "overloaded"),
    ],
)
async def test_failures_are_reported(response: httpx.Response, reason: str) -> None:
    respx.post(_URL).mock(return_value=response)
    adapter = GroqAdapter(api_key="gsk-test", model="openai/gpt-oss-20b")
    with pytest.raises(IntegrationError, match=reason):
        async for _ in adapter.stream(_HI):
            pass
    await adapter.aclose()


def test_build_provider_needs_key_and_model() -> None:
    settings = MagicMock(llm_provider=SettingsProvider.GROQ, llm_model=None, groq_api_key=None)
    with pytest.raises(ConfigurationError, match="LLM_MODEL"):
        _build_provider(settings)
    settings.llm_model = "openai/gpt-oss-20b"
    with pytest.raises(ConfigurationError, match="GROQ_API_KEY"):
        _build_provider(settings)
    settings.groq_api_key = SecretStr("gsk-test")
    assert isinstance(_build_provider(settings), GroqAdapter)


def test_estimate_leans_high_for_other_scripts() -> None:
    assert estimate_tokens([Message(role="user", content="नमस्ते")]) == 6


@respx.mock
@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        (["Fast【4】."], "Fast[4]."),
        (["Fast", "【", "4", "†L1-L9", "】【5】", " ok"], "Fast[4][5] ok"),
        (["See 【note】 here"], "See 【note】 here"),
        (["left open 【4"], "left open 【4"),
        (["【" + "x" * 60, "y"], "【" + "x" * 60 + "y"),
    ],
)
async def test_source_markers_become_square_brackets(pieces: list[str], expected: str) -> None:
    body = b"".join(_content(p) for p in pieces) + b"data: [DONE]\n\n"
    respx.post(_URL).mock(return_value=httpx.Response(200, content=body))
    adapter = GroqAdapter(api_key="k", model="openai/gpt-oss-120b")
    parts = [d.text async for d in adapter.stream(_HI)]
    await adapter.aclose()
    assert "".join(parts) == expected
    assert all(parts)


@respx.mock
@pytest.mark.parametrize(
    ("headers", "message", "shown"),
    [
        ({"retry-after": "9"}, "Rate limit reached", "in about 9 seconds"),
        ({}, "Rate limit. Please try again in 8.07s.", "in about 9 seconds"),
        ({}, "Rate limit. Please try again in 7m12.5s.", "in about 8 minutes"),
        ({}, "Too many requests", "in a minute"),
    ],
)
async def test_busy_provider_tells_the_user_to_wait(
    headers: dict[str, str], message: str, shown: str
) -> None:
    respx.post(_URL).mock(
        return_value=httpx.Response(429, headers=headers, json={"error": {"message": message}})
    )
    adapter = GroqAdapter(api_key="k", model="openai/gpt-oss-120b")
    with pytest.raises(ProviderBusyError) as caught:
        _ = [d async for d in adapter.stream(_HI)]
    await adapter.aclose()
    event = _failure_event(caught.value, "c1")
    assert event.code == "provider_busy"
    assert shown in event.detail
    assert _failure_event(IntegrationError("groq", "HTTP 500"), "c1").code == "internal_error"
