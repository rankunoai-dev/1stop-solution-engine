"""Unit tests for AnthropicAdapter and GeminiAdapter."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from pydantic import SecretStr

from src.core.errors import ConfigurationError, IntegrationError
from src.integrations.llm.anthropic_adapter import ANTHROPIC_BASE_URL, AnthropicAdapter
from src.integrations.llm.base import LLMProvider, Message
from src.integrations.llm.gemini_adapter import GEMINI_BASE_URL, GeminiAdapter
from src.modules.assistant.answer import _build_provider
from src.modules.platform.settings import LLMProvider as SettingsProvider


class TestAnthropicAdapter:
    def test_satisfies_protocol(self) -> None:
        assert isinstance(
            AnthropicAdapter(api_key="sk-test", model="claude-haiku-4-5-20251001"),
            LLMProvider,
        )

    @respx.mock
    async def test_streams_deltas_and_computes_cost(self) -> None:
        ev_hello = json.dumps(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello "}}
        )
        ev_world = json.dumps(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "world"}}
        )
        sse_body = "\n".join(
            [
                'data: {"type":"message_start","message":{"usage":{"input_tokens":1000}}}',
                f"data: {ev_hello}",
                f"data: {ev_world}",
                'data: {"type":"message_delta","usage":{"output_tokens":500}}',
                "data: [DONE]",
                "",
            ]
        )
        respx.post(f"{ANTHROPIC_BASE_URL}/v1/messages").mock(
            return_value=httpx.Response(200, text=sse_body)
        )
        adapter = AnthropicAdapter(api_key="sk-test", model="claude-haiku-4-5-20251001")
        chunks = [
            d.text
            async for d in adapter.stream(
                [Message(role="system", content="sys"), Message(role="user", content="hi")]
            )
        ]
        await adapter.aclose()

        assert "".join(chunks) == "Hello world"
        usage = await adapter.get_usage()
        assert usage.input_tokens == 1000
        assert usage.output_tokens == 500
        assert usage.cost_usd > Decimal("0")

    @respx.mock
    async def test_stream_error_event_raises_integration_error(self) -> None:
        sse_body = 'data: {"type":"error","error":{"message":"overloaded"}}\n\n'
        respx.post(f"{ANTHROPIC_BASE_URL}/v1/messages").mock(
            return_value=httpx.Response(200, text=sse_body)
        )
        adapter = AnthropicAdapter(api_key="sk-test", model="claude-haiku-4-5-20251001")
        with pytest.raises(IntegrationError, match="overloaded"):
            _ = [d async for d in adapter.stream([Message(role="user", content="hi")])]
        await adapter.aclose()


class TestGeminiAdapter:
    def test_satisfies_protocol(self) -> None:
        assert isinstance(
            GeminiAdapter(api_key="gem-test", model="gemini-3.5-flash-lite"),
            LLMProvider,
        )

    @respx.mock
    async def test_streams_deltas_and_computes_cost(self) -> None:
        ev1 = json.dumps({"candidates": [{"content": {"parts": [{"text": "Hi "}]}}]})
        ev2 = json.dumps(
            {
                "candidates": [{"content": {"parts": [{"text": "there"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 2000,
                    "candidatesTokenCount": 900,
                    "thoughtsTokenCount": 100,
                },
            }
        )
        sse_body = f"data: {ev1}\n\ndata: {ev2}\n\n"
        route = respx.post(
            f"{GEMINI_BASE_URL}/v1beta/models/gemini-3.5-flash-lite:streamGenerateContent"
        ).mock(return_value=httpx.Response(200, text=sse_body))

        adapter = GeminiAdapter(api_key="gem-test", model="gemini-3.5-flash-lite")
        chunks = [
            d.text
            async for d in adapter.stream(
                [Message(role="system", content="sys"), Message(role="user", content="hi")]
            )
        ]
        await adapter.aclose()

        assert "".join(chunks) == "Hi there"
        request = route.calls.last.request
        assert "gem-test" not in str(request.url)
        assert request.headers["x-goog-api-key"] == "gem-test"
        usage = await adapter.get_usage()
        assert usage.input_tokens == 2000
        assert usage.output_tokens == 1000
        assert usage.cost_usd > Decimal("0")


class TestBuildProvider:
    def test_builds_anthropic_and_gemini(self) -> None:
        s_ant = MagicMock()
        s_ant.llm_provider = SettingsProvider.ANTHROPIC
        s_ant.anthropic_api_key = SecretStr("sk-ant")
        s_ant.llm_model = "claude-haiku-4-5-20251001"
        assert isinstance(_build_provider(s_ant), AnthropicAdapter)

        s_gem = MagicMock()
        s_gem.llm_provider = SettingsProvider.GEMINI
        s_gem.gemini_api_key = SecretStr("gem-key")
        s_gem.llm_model = "gemini-3.5-flash-lite"
        assert isinstance(_build_provider(s_gem), GeminiAdapter)

    def test_missing_api_key_raises_configuration_error(self) -> None:
        s = MagicMock()
        s.llm_provider = SettingsProvider.ANTHROPIC
        s.anthropic_api_key = None
        with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
            _build_provider(s)

    @pytest.mark.parametrize("provider", [SettingsProvider.ANTHROPIC, SettingsProvider.GEMINI])
    def test_paid_provider_needs_a_model(self, provider: SettingsProvider) -> None:
        s = MagicMock()
        s.llm_provider = provider
        s.llm_model = None
        with pytest.raises(ConfigurationError, match="LLM_MODEL"):
            _build_provider(s)


def test_anthropic_request_has_no_temperature() -> None:
    adapter = AnthropicAdapter(api_key="sk-test", model="claude-haiku-4-5")
    payload = adapter._build_payload(  # noqa: SLF001
        [Message(role="user", content="hi")], max_tokens=10
    )
    assert "temperature" not in payload


class TestApiErrors:
    @respx.mock
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (
                '{"error": {"message": "Your credit balance is too low"}}',
                "credit balance is too low",
            ),
            ("<html>gateway</html>", "HTTP 400: Bad Request"),
        ],
    )
    async def test_provider_reason_is_reported(self, body: str, expected: str) -> None:
        respx.post(url__startswith=ANTHROPIC_BASE_URL).mock(httpx.Response(400, text=body))
        respx.post(url__startswith=GEMINI_BASE_URL).mock(httpx.Response(400, text=body))
        for adapter in (
            AnthropicAdapter(api_key="k", model="claude-haiku-4-5"),
            GeminiAdapter(api_key="k", model="gemini-3.5-flash-lite"),
        ):
            with pytest.raises(IntegrationError, match=expected):
                async for _ in adapter.stream([Message(role="user", content="hi")]):
                    pass
