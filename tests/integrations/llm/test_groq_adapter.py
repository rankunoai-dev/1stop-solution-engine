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

from src.core.errors import ConfigurationError, IntegrationError
from src.integrations.llm._stream import estimate_tokens
from src.integrations.llm.base import LLMProvider, Message
from src.integrations.llm.groq_adapter import GROQ_BASE_URL, GroqAdapter
from src.modules.assistant.answer import _build_provider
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
