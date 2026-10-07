"""Unit tests for catalog.draft — DraftCardTool (R1.11)."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.modules.catalog.draft import DraftCardTool, DraftRequest, _extract_json
from src.modules.catalog.schemas import CardFieldEvidence, ToolCard

# ---------------------------------------------------------------------------
# _extract_json helpers
# ---------------------------------------------------------------------------


class TestExtractJson:
    def test_clean_json_object(self) -> None:
        data = {"card": {"problem": "x"}, "evidence": {}}
        result = _extract_json(json.dumps(data))
        assert result["card"] == {"problem": "x"}

    def test_strips_markdown_fences(self) -> None:
        raw = '```json\n{"card": {}, "evidence": {}}\n```'
        result = _extract_json(raw)
        assert result == {"card": {}, "evidence": {}}

    def test_invalid_json_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="Not valid JSON"):
            _extract_json("not json")

    def test_json_array_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="root must be an object"):
            _extract_json("[1, 2, 3]")


# ---------------------------------------------------------------------------
# DraftCardTool.execute
# ---------------------------------------------------------------------------

_VALID_RESPONSE = json.dumps(
    {
        "card": {
            "problem": "automates SEO audits",
            "inputs": "URL",
            "outputs": "report",
            "how_to_run": "python audit.py <url>",
            "stack": "Python 3.11",
            "entry_points": ["audit.py"],
            "capabilities": ["crawl", "score"],
            "guardrails": [],
            "limitations": ["max 100 pages"],
        },
        "evidence": {
            "problem": "README line 1",
            "inputs": "README line 5",
            "outputs": "README line 10",
            "how_to_run": "README §usage",
            "stack": "1stop.yaml:stack",
            "entry_points": "1stop.yaml:entry_points",
            "capabilities": "1stop.yaml:capabilities",
            "guardrails": "",
            "limitations": "README §limitations",
        },
    }
)


def _make_mock_provider(responses: list[str]) -> MagicMock:
    """Return a mock LLMProvider that yields responses in sequence."""
    provider = MagicMock()
    provider.count_tokens = AsyncMock(return_value=50)

    call_count = 0

    async def _stream(messages: object, *, max_tokens: int, temperature: float):  # type: ignore[misc]
        nonlocal call_count
        text = responses[min(call_count, len(responses) - 1)]
        call_count += 1
        yield MagicMock(text=text)

    provider.stream = _stream

    provider.get_usage = AsyncMock(
        return_value=MagicMock(input_tokens=50, output_tokens=100, cost_usd=Decimal("0"))
    )
    return provider


def _make_mock_guard() -> MagicMock:
    guard = MagicMock()
    guard.reserve = AsyncMock()
    guard.record = AsyncMock()
    return guard


class TestDraftCardToolExecute:
    @pytest.mark.asyncio
    async def test_valid_response_returns_draft_result(self) -> None:
        provider = _make_mock_provider([_VALID_RESPONSE])
        guard = _make_mock_guard()
        tool = DraftCardTool(provider=provider, guard=guard)
        conn = AsyncMock()

        request = DraftRequest(tool_name="seo-audit", context="docs here")
        result = await tool.execute(request, conn)

        assert isinstance(result.card, ToolCard)
        assert result.card.problem == "automates SEO audits"
        assert isinstance(result.evidence, CardFieldEvidence)
        guard.reserve.assert_awaited_once()
        guard.record.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_json_first_attempt_retries_and_succeeds(self) -> None:
        provider = _make_mock_provider(["not json", _VALID_RESPONSE])
        guard = _make_mock_guard()
        tool = DraftCardTool(provider=provider, guard=guard)
        conn = AsyncMock()

        result = await tool.execute(DraftRequest(tool_name="t", context="c"), conn)

        assert result.card.problem == "automates SEO audits"
        # reserve once, record once (success)
        guard.reserve.assert_awaited_once()
        guard.record.assert_awaited_once()
        # second arg to record should not have status=failed
        call_kwargs = guard.record.call_args.kwargs
        assert call_kwargs.get("status") != "failed"

    @pytest.mark.asyncio
    async def test_invalid_json_both_attempts_raises_and_records_failure(
        self,
    ) -> None:
        provider = _make_mock_provider(["bad", "also bad"])
        guard = _make_mock_guard()
        tool = DraftCardTool(provider=provider, guard=guard)
        conn = AsyncMock()

        with pytest.raises(ValueError, match="2 attempts"):
            await tool.execute(DraftRequest(tool_name="t", context="c"), conn)

        guard.record.assert_awaited_once()
        call_kwargs = guard.record.call_args.kwargs
        assert call_kwargs.get("status") == "failed"

    @pytest.mark.asyncio
    async def test_extra_card_field_raises_validation_error_on_first_attempt(
        self,
    ) -> None:
        """StrictModel (extra='forbid') rejects unknown fields from the LLM."""
        bad_response = json.dumps(
            {
                "card": {
                    "problem": "ok",
                    "inputs": "",
                    "outputs": "",
                    "how_to_run": "",
                    "stack": "",
                    "entry_points": [],
                    "capabilities": [],
                    "guardrails": [],
                    "limitations": [],
                    "unexpected_field": "should fail",
                },
                "evidence": {
                    "problem": "",
                    "inputs": "",
                    "outputs": "",
                    "how_to_run": "",
                    "stack": "",
                    "entry_points": "",
                    "capabilities": "",
                    "guardrails": "",
                    "limitations": "",
                },
            }
        )
        # Second attempt also invalid → overall failure
        provider = _make_mock_provider([bad_response, bad_response])
        guard = _make_mock_guard()
        tool = DraftCardTool(provider=provider, guard=guard)
        conn = AsyncMock()

        with pytest.raises(ValueError, match="2 attempts"):
            await tool.execute(DraftRequest(tool_name="t", context="c"), conn)
