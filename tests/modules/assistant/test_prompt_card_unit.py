"""The order of the pipeline without a database, so CI checks every path as well.

The database steps are replaced by fixed results.  The SQL behind them is tested in
``test_prompt_card_pipeline.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.errors import IntegrationError, ProviderBusyError
from src.modules.assistant import prompt_card
from src.modules.assistant.cache import CachedAnswer
from src.modules.assistant.card_resources import ToolResources
from src.modules.assistant.prompt_card import Outcome, PromptCardPipeline, PromptCardResult
from src.modules.catalog.schemas import ToolCard
from src.modules.platform.settings import OneStopSettings
from src.modules.platform.spend import CapExceededError, PersistedSpendGuard
from src.modules.retrieval.confidence import MatchThresholds, RequirementScore, ToolMatch
from tests.modules.assistant.test_prompt_card_parts import DRAFT, _resources
from tests.support.fakes import ScriptedLLM, WordEmbedder

JUDGED: dict[str, Any] = {"gap": "No sorting.", "plain_explanation": "One option is missing."}
SMALL = {"bridgeable": True, "complexity": "code_small", **JUDGED}
NOTHING = {"bridgeable": True, "complexity": "none", **JUDGED}
TOO_BIG = {"bridgeable": False, "complexity": "too_complex", **JUDGED}
GOOD = {"ok": True, "problems": []}
BAD = {"ok": False, "problems": ["Which column?"]}


class _Pipeline:
    """The pipeline with a fixed match score and tool, and a cache in memory."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.score = 0.6
        self.resources: ToolResources = _resources()
        self.saved: dict[str, str] = {}
        self.settled: list[tuple[str, Decimal]] = []

        async def find(*_a: Any, **_k: Any) -> ToolMatch:
            requirement = RequirementScore(text="Sort the rows", score=self.score)
            return ToolMatch(tool_id=self.resources.facts.tool_id, requirements=[requirement])

        async def lookup(_conn: Any, key: str) -> CachedAnswer | None:
            return CachedAnswer(self.saved[key], []) if key in self.saved else None

        async def write(_c: Any, _s: Any, key: str, answer: str, _ids: Any) -> None:
            self.saved[key] = answer

        async def settle(
            _g: Any, _c: Any, _i: Any, *, cost: Decimal, status: str, **_k: Any
        ) -> None:
            self.settled.append((status, cost))

        async def facts(*_a: Any, **_k: Any) -> Any:
            return self.resources.facts

        async def gather(*_a: Any, **_k: Any) -> ToolResources:
            return self.resources

        monkeypatch.setattr(prompt_card, "find_best_tool", find)
        monkeypatch.setattr(
            prompt_card, "load_thresholds", AsyncMock(return_value=MatchThresholds())
        )
        monkeypatch.setattr(prompt_card, "load_facts", facts)
        monkeypatch.setattr(prompt_card, "gather_resources", gather)
        monkeypatch.setattr(prompt_card, "cache_lookup", lookup)
        monkeypatch.setattr(prompt_card, "cache_write", write)
        self.reserve = AsyncMock()
        monkeypatch.setattr(PersistedSpendGuard, "reserve", self.reserve)
        monkeypatch.setattr(PersistedSpendGuard, "record", AsyncMock(return_value=uuid.uuid4()))
        monkeypatch.setattr(PersistedSpendGuard, "settle", settle)

    async def run(self, **replies: list[Any]) -> PromptCardResult:
        @asynccontextmanager
        async def connect() -> AsyncGenerator[Any, None]:
            yield MagicMock()

        pipeline = PromptCardPipeline(
            connect=connect,
            embedder=WordEmbedder(),
            make_provider=lambda: ScriptedLLM(**replies),
            settings=OneStopSettings(_env_file=None),
        )
        return await pipeline.run("Sort the rows", space_id=uuid.UUID(int=1))


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> _Pipeline:
    return _Pipeline(monkeypatch)


@pytest.mark.parametrize(
    ("score", "replies", "outcome"),
    [
        (0.9, {}, Outcome.RUN_GUIDE),
        (0.1, {}, Outcome.NO_MATCH),
        (0.6, {"judge": [NOTHING]}, Outcome.RUN_GUIDE),
        (0.6, {"judge": [{**NOTHING, "gap": ""}]}, Outcome.RUN_GUIDE),
        (0.6, {"judge": [{**SMALL, "gap": " "}]}, Outcome.FAILED),
        (0.6, {"judge": [TOO_BIG]}, Outcome.NOT_BRIDGEABLE),
        (0.6, {"judge": [SMALL], "writer": [DRAFT], "checker": [GOOD]}, Outcome.PROMPT_CARD),
        (
            0.6,
            {"judge": [SMALL], "writer": [DRAFT, DRAFT], "checker": [BAD, GOOD]},
            Outcome.PROMPT_CARD,
        ),
        (0.6, {"judge": [SMALL], "writer": [DRAFT] * 2, "checker": [BAD] * 2}, Outcome.FAILED),
        (0.6, {"judge": [SMALL], "writer": ["no", "{no}"]}, Outcome.FAILED),
        (0.6, {"judge": [{"bridgeable": True}]}, Outcome.FAILED),
        (0.6, {"judge": [IntegrationError("ai", "down")]}, Outcome.FAILED),
        (0.6, {"judge": [ProviderBusyError("ai", "busy", 3600)]}, Outcome.FAILED),
    ],
)
async def test_every_path(
    pipeline: _Pipeline, score: float, replies: dict[str, list[Any]], outcome: Outcome
) -> None:
    pipeline.score = score
    result = await pipeline.run(**replies)
    assert result.outcome is outcome
    assert (result.card is not None) == (outcome is Outcome.PROMPT_CARD)
    saved = outcome in (Outcome.PROMPT_CARD, Outcome.NOT_BRIDGEABLE) or "judge" in replies
    assert bool(pipeline.saved) == (saved and outcome is not Outcome.FAILED)


async def test_saved_card_needs_no_ai(pipeline: _Pipeline) -> None:
    first = await pipeline.run(judge=[SMALL], writer=[DRAFT], checker=[GOOD])
    again = await pipeline.run()
    assert again == first.model_copy(update={"cached": True})


async def test_saved_result_of_another_shape_is_ignored(pipeline: _Pipeline) -> None:
    await pipeline.run(judge=[TOO_BIG])
    pipeline.saved = dict.fromkeys(pipeline.saved, '{"old": true}')
    assert (await pipeline.run(judge=[TOO_BIG])).cached is False


async def test_restricted_documents_are_not_saved(pipeline: _Pipeline) -> None:
    pipeline.resources.docs[0].restricted = True
    result = await pipeline.run(judge=[SMALL], writer=[DRAFT], checker=[GOOD])
    assert result.outcome is Outcome.PROMPT_CARD
    assert pipeline.saved == {}


async def test_cap_reached(pipeline: _Pipeline) -> None:
    zero = Decimal("0")
    pipeline.reserve.side_effect = CapExceededError("day_cap", zero, zero, zero)
    assert (await pipeline.run(judge=[SMALL])).outcome is Outcome.CAP_REACHED
    assert pipeline.settled == []


async def test_real_cost_is_booked_also_for_an_unreadable_reply(pipeline: _Pipeline) -> None:
    await pipeline.run(judge=["no json"])
    assert pipeline.settled == [("error", Decimal("0.001"))]


async def test_unknown_stack(pipeline: _Pipeline) -> None:
    pipeline.score = 0.9
    pipeline.resources = _resources(card=ToolCard(stack="COBOL", how_to_run="Ask the mainframe."))
    written = await pipeline.run(
        writer=[{"steps": ["Open it.", "Run it."], "you_should_see": "A file."}]
    )
    assert "2. Run it." in written.message
    pipeline.saved.clear()
    fallback = await pipeline.run(writer=["no json"])
    assert "Ask the mainframe." in fallback.message
    assert pipeline.saved == {}
