"""DraftCardTool — LLM-backed tool-card generator (R1.11).

Follows the ``AnswerLLMTool`` pattern (not a ``BaseTool`` subclass) because
the call is async and needs a live DB connection for spend accounting.

One structured call per invocation; retries once on invalid JSON before
raising ``ValueError``.  Cost is recorded with ``purpose="card_draft"`` so
it appears in the admin spend dashboard.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.schemas import RiskClass, ToolMetadata
from src.integrations.llm.base import LLMProvider, Message, Usage
from src.integrations.llm.pricing import cost_usd
from src.modules.catalog.schemas import CardFieldEvidence, ToolCard
from src.modules.platform.spend import PersistedSpendGuard

__all__ = ["DraftCardTool", "DraftRequest", "DraftResult"]

_SYSTEM = (
    "You are a technical documentation writer for an internal tool registry.\n"
    "Given tool documentation excerpts, extract and return a JSON object with exactly "
    "these fields:\n"
    "{\n"
    '  "card": {\n'
    '    "problem": "<what problem the tool solves>",\n'
    '    "inputs": "<what inputs it accepts>",\n'
    '    "outputs": "<what it produces>",\n'
    '    "how_to_run": "<step-by-step guide>",\n'
    '    "stack": "<technology stack>",\n'
    '    "entry_points": ["<main entry point files/commands>"],\n'
    '    "capabilities": ["<key capabilities>"],\n'
    '    "guardrails": ["<things this tool must never do>"],\n'
    '    "limitations": ["<known limitations>"]\n'
    "  },\n"
    '  "evidence": {\n'
    '    "problem": "<source text that supports the problem field>",\n'
    '    "inputs": "<source text for inputs>",\n'
    '    "outputs": "<source text for outputs>",\n'
    '    "how_to_run": "<source text for how_to_run>",\n'
    '    "stack": "<source text for stack>",\n'
    '    "entry_points": "<source text for entry_points>",\n'
    '    "capabilities": "<source text for capabilities>",\n'
    '    "guardrails": "<source text for guardrails>",\n'
    '    "limitations": "<source text for limitations>"\n'
    "  }\n"
    "}\n"
    "Return ONLY the JSON object. No markdown fences, no explanation."
)


def _extract_json(text: str) -> dict[str, object]:
    """Parse the first JSON object from *text*; raise ``ValueError`` if none."""
    stripped = text.strip()
    # Strip markdown code fences if present
    stripped = re.sub(r"^```(?:json)?\s*\n?", "", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\n?```\s*$", "", stripped)
    try:
        result = json.loads(stripped)
        if not isinstance(result, dict):
            raise ValueError("JSON root must be an object")
        return result
    except json.JSONDecodeError as exc:
        raise ValueError(f"Not valid JSON: {exc}") from exc


@dataclass
class DraftRequest:
    """Input for a single card-draft call."""

    tool_name: str
    context: str
    max_tokens: int = 1024
    provider_name: str = "ollama"
    model_name: str = "llama3.2"


@dataclass
class DraftResult:
    """Output of a successful card-draft call."""

    card: ToolCard
    evidence: CardFieldEvidence
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


class DraftCardTool:
    """Draft a ``ToolCard`` from tool documentation using one LLM call.

    Follows the ``AnswerLLMTool`` pattern: async, accepts a DB connection for
    spend accounting, retries once on malformed JSON.
    """

    metadata: ClassVar[ToolMetadata] = ToolMetadata(
        name="catalog.draft_card",
        version="1.0.0",
        risk_class=RiskClass.FINANCIAL,
        summary="Generates a ToolCard from tool docs using one structured LLM call.",
        estimated_cost_usd=0.05,
    )

    def __init__(self, provider: LLMProvider, guard: PersistedSpendGuard) -> None:
        """Initialise with an LLM provider and a spend guard."""
        self._provider = provider
        self._guard = guard

    async def execute(self, request: DraftRequest, conn: AsyncConnection) -> DraftResult:
        """Run the governed draft call.

        1. Estimate cost and ``reserve()`` against the day/month cap.
        2. Call the LLM; parse JSON → ToolCard + CardFieldEvidence.
        3. Retry once if the JSON is invalid or schema validation fails.
        4. ``record()`` the actual token counts and cost.

        Raises:
            CapExceededError: Day/month cap exceeded.
            ValueError: LLM produced invalid JSON after 2 attempts.
        """
        messages: list[Message] = [
            Message(role="system", content=_SYSTEM),
            Message(
                role="user",
                content=f"Tool: {request.tool_name}\n\n{request.context}",
            ),
        ]
        input_est = await self._provider.count_tokens(messages)
        cost_est = cost_usd(
            request.provider_name,
            request.model_name,
            input_est,
            request.max_tokens,
        )
        await self._guard.reserve(conn, cost_est)

        try:
            card, evidence, usage = await self._call_once(request, messages)
        except (ValueError, ValidationError) as first_err:
            retry_messages = [
                *messages,
                Message(
                    role="user",
                    content=(
                        f"That response was not valid JSON. Error: {first_err}. "
                        "Return ONLY the JSON object, nothing else."
                    ),
                ),
            ]
            try:
                card, evidence, usage = await self._call_once(request, retry_messages)
            except (ValueError, ValidationError) as second_err:
                await self._guard.record(
                    conn,
                    purpose="card_draft",
                    provider=request.provider_name,
                    model=request.model_name,
                    input_tokens=0,
                    output_tokens=0,
                    cost=Decimal("0"),
                    status="failed",
                )
                raise ValueError(
                    f"LLM failed to produce valid card JSON after 2 attempts: {second_err}"
                ) from second_err

        await self._guard.record(
            conn,
            purpose="card_draft",
            provider=request.provider_name,
            model=request.model_name,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost=usage.cost_usd,
        )
        return DraftResult(
            card=card,
            evidence=evidence,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=usage.cost_usd,
        )

    async def _call_once(
        self,
        request: DraftRequest,
        messages: list[Message],
    ) -> tuple[ToolCard, CardFieldEvidence, Usage]:
        """Stream one LLM call and parse the result."""
        full_text = ""
        async for delta in self._provider.stream(
            messages,
            max_tokens=request.max_tokens,
            temperature=0.3,
        ):
            full_text += delta.text
        usage = await self._provider.get_usage()
        raw = _extract_json(full_text)
        card = ToolCard.model_validate(raw.get("card", {}))
        evidence = CardFieldEvidence.model_validate(raw.get("evidence", {}))
        return card, evidence, usage
