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
from tests.modules.assistant.test_prompt_card_parts import DRAFT, _resources
from tests.support.fakes import ScriptedLLM, WordEmbedder

CLEAR: dict[str, Any] = {"clear": True, "goal": "Sorted rows.", "needs": ["Sort the rows"]}
UNCLEAR = {"clear": False, "question": "Which report?"}
GOOD = {"ok": True, "problems": []}
BAD = {"ok": False, "problems": ["Which column?"]}


def _judged(status: str, **changes: Any) -> dict[str, Any]:
    quote = "`clean.py` is the whole tool" if status == "covered" else ""
    tool = "" if status == "none" else "CSV Cleaner"
    fit = {"covered": "does_it", "none": "none"}.get(status, "gap")
    outside = [{"kind": "library", "name": "pandas"}] if status == "too_big" else []
    verdict = {"need": 1, "fit": fit, "tool": tool, "evidence": quote, "outside": outside}
    return {
        "verdicts": [{**verdict, **changes}],
        "gap": "No sorting." if status == "prompt" else "",
        "plain_explanation": "One option is missing.",
    }


SMALL, TOO_BIG = _judged("prompt"), _judged("too_big")
COVERED, NOTHING = _judged("covered"), _judged("none")
GUESS = [{"kind": "service", "name": "Slack"}]
INVENTED = _judged("covered", evidence="It sorts rows by any column.")


class _Pipeline:
    """The pipeline with one fixed tool, and a cache in memory."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.found = True
        self.resources: ToolResources = _resources()
        self.saved: dict[str, str] = {}
        self.settled: list[tuple[str, Decimal]] = []

        async def find(*_a: Any, **_k: Any) -> list[uuid.UUID]:
            return [self.resources.facts.tool_id] if self.found else []

        async def key(_p: Any, _c: Any, run: Any) -> str:
            return str(run.problem)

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

        monkeypatch.setattr(prompt_card, "find_tools", find)
        monkeypatch.setattr(PromptCardPipeline, "_cache_key", key)
        monkeypatch.setattr(prompt_card, "load_facts", facts)
        monkeypatch.setattr(prompt_card, "gather_resources", gather)
        monkeypatch.setattr(prompt_card, "cache_lookup", lookup)
        monkeypatch.setattr(prompt_card, "cache_write", write)
        self.reserve = AsyncMock()
        monkeypatch.setattr(PersistedSpendGuard, "reserve", self.reserve)
        monkeypatch.setattr(PersistedSpendGuard, "record", AsyncMock(return_value=uuid.uuid4()))
        monkeypatch.setattr(PersistedSpendGuard, "settle", settle)

    async def run(self, **replies: list[Any]) -> PromptCardResult:
        return await self.run_with(ScriptedLLM(**{"reader": [CLEAR], **replies}))

    async def run_with(self, llm: ScriptedLLM) -> PromptCardResult:
        @asynccontextmanager
        async def connect() -> AsyncGenerator[Any, None]:
            yield MagicMock()

        pipeline = PromptCardPipeline(
            connect=connect,
            embedder=WordEmbedder(),
            make_provider=lambda: llm,
            settings=OneStopSettings(_env_file=None),
        )
        return await pipeline.run("Sort the rows", space_id=uuid.UUID(int=1))


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> _Pipeline:
    return _Pipeline(monkeypatch)


@pytest.mark.parametrize(
    ("replies", "outcome"),
    [
        ({"reader": [UNCLEAR]}, Outcome.UNCLEAR),
        ({"reader": ["no json"]}, Outcome.FAILED),
        ({"judge": [NOTHING]}, Outcome.NO_MATCH),
        ({"judge": [COVERED]}, Outcome.RUN_GUIDE),
        ({"judge": [TOO_BIG]}, Outcome.NOT_BRIDGEABLE),
        ({"judge": [INVENTED, TOO_BIG]}, Outcome.NOT_BRIDGEABLE),
        ({"judge": [_judged("too_big", tool="")]}, Outcome.NO_MATCH),
        ({"judge": [_judged("prompt", outside=GUESS), TOO_BIG]}, Outcome.NOT_BRIDGEABLE),
        ({"judge": [_judged("prompt", outside=GUESS)] * 2}, Outcome.FAILED),
        ({"judge": [INVENTED, INVENTED]}, Outcome.FAILED),
        ({"judge": [_judged("prompt", tool="Magic"), "no json"]}, Outcome.FAILED),
        ({"judge": [_judged("prompt", need=2), {**SMALL, "gap": ""}]}, Outcome.FAILED),
        ({"judge": [SMALL], "writer": [DRAFT], "checker": [GOOD]}, Outcome.PROMPT_CARD),
        (
            {"judge": [SMALL], "writer": [DRAFT, DRAFT], "checker": [BAD, GOOD]},
            Outcome.PROMPT_CARD,
        ),
        ({"judge": [SMALL], "writer": [DRAFT] * 2, "checker": [BAD] * 2}, Outcome.FAILED),
        ({"judge": [SMALL], "writer": ["no", "{no}"]}, Outcome.FAILED),
        ({"judge": [IntegrationError("ai", "down")]}, Outcome.FAILED),
        ({"judge": [ProviderBusyError("ai", "busy", 3600)]}, Outcome.FAILED),
    ],
)
async def test_every_path(
    pipeline: _Pipeline, replies: dict[str, list[Any]], outcome: Outcome
) -> None:
    result = await pipeline.run(**replies)
    assert result.outcome is outcome
    assert (result.card is not None) == (outcome is Outcome.PROMPT_CARD)
    assert bool(pipeline.saved) == (outcome is not Outcome.FAILED)


async def test_a_broken_limit_is_never_ready(pipeline: _Pipeline) -> None:
    reader = [{**CLEAR, "limits": ["Do not change the input file"]}]
    silent, broken, kept = (
        {**COVERED, "limits": limits}
        for limits in ([], [{"limit": 1, "kept": False}], [{"limit": 1, "kept": True}])
    )
    for wrong in (silent, broken):
        assert (await pipeline.run(reader=reader, judge=[wrong] * 2)).outcome is Outcome.FAILED
    result = await pipeline.run(reader=reader, judge=[wrong, kept])
    assert result.outcome is Outcome.RUN_GUIDE
    assert result.limits == ["Do not change the input file"]


async def test_no_tool_found_needs_no_judge(pipeline: _Pipeline) -> None:
    pipeline.found = False
    result = await pipeline.run()
    assert result.outcome is Outcome.NO_MATCH
    assert [n.status for n in result.needs] == ["none"]


async def test_the_user_sees_why_it_is_too_big(pipeline: _Pipeline) -> None:
    result = await pipeline.run(judge=[TOO_BIG])
    assert result.needs[0].reason == "Needs pandas to be installed"


QUICK = {"prompt": "Sort the rows by date.", "you_should_see": "The oldest row first."}


@pytest.mark.parametrize(("chat_with", "runs_tool"), [("users_file", False), ("tool_result", True)])
async def test_a_chat_can_do_it_without_changing_the_tool(
    pipeline: _Pipeline, chat_with: str, runs_tool: bool
) -> None:
    # A chat reads other file types, so only a service or an account stands in the way.
    library = [{"kind": "library", "name": "pandas"}]
    judged = _judged("prompt", chat_with=chat_with, outside=library)
    bad = {**QUICK, "prompt": "Sort by [your column]."}
    result = await pipeline.run(judge=[judged], writer=[bad, QUICK])
    assert result.outcome is Outcome.PROMPT_CARD
    assert result.card is None
    assert result.paste_text is not None
    assert result.paste_text.startswith("Sort the rows by date.")
    assert "ask me before you start" in result.paste_text
    assert result.paste_text in result.message
    assert bool(result.guides) == runs_tool
    assert any("your own file" in s for s in result.your_steps) != runs_tool


@pytest.mark.parametrize(("chat_with", "sees_tool"), [("users_file", False), ("tool_result", True)])
async def test_the_writer_sees_only_a_tool_that_is_used(
    pipeline: _Pipeline, chat_with: str, sees_tool: bool
) -> None:
    llm = ScriptedLLM(
        reader=[CLEAR], judge=[_judged("prompt", chat_with=chat_with)], writer=[QUICK]
    )
    await pipeline.run_with(llm)
    assert ("clean.py" in llm.asked[2][1]) == sees_tool


async def test_a_skill_goes_into_the_chat(pipeline: _Pipeline) -> None:
    pipeline.resources = _resources(card=ToolCard(stack="Claude skill", entry_points=["SKILL.md"]))
    result = await pipeline.run(judge=[_judged("prompt", chat_with="tool_result")], writer=[QUICK])
    assert result.guides == []
    assert any("files of CSV Cleaner" in s for s in result.your_steps)


async def test_a_chat_cannot_reach_a_service(pipeline: _Pipeline) -> None:
    account = [{"kind": "account", "name": "Slack"}]
    judged = _judged("prompt", chat_with="users_file", outside=account)
    result = await pipeline.run(judge=[judged])
    assert result.outcome is Outcome.NOT_BRIDGEABLE
    assert result.needs[0].reason == "Needs an account or key for Slack"


async def test_verdicts_are_asked_without_randomness(pipeline: _Pipeline) -> None:
    llm = ScriptedLLM(reader=[CLEAR], judge=[TOO_BIG])
    await pipeline.run_with(llm)
    assert llm.temperatures == [0, 0]


async def test_the_user_sees_the_proof(pipeline: _Pipeline) -> None:
    result = await pipeline.run(judge=[_judged("covered", how="Add --sort")])
    need = result.needs[0]
    assert (need.text, need.tool_name, need.how) == ("Sort the rows", "CSV Cleaner", "Add --sort")
    assert need.evidence == "`clean.py` is the whole tool"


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
    assert (await pipeline.run()).outcome is Outcome.CAP_REACHED
    assert pipeline.settled == []


async def test_real_cost_is_booked_also_for_an_unreadable_reply(pipeline: _Pipeline) -> None:
    await pipeline.run(reader=["no json"])
    assert pipeline.settled == [("error", Decimal("0.001"))]


async def test_unknown_stack(pipeline: _Pipeline) -> None:
    pipeline.resources = _resources(card=ToolCard(stack="COBOL", how_to_run="Ask the mainframe."))
    written = await pipeline.run(
        judge=[COVERED], writer=[{"steps": ["Open it.", "Run it."], "you_should_see": "A file."}]
    )
    assert "2. Run it." in written.message
    pipeline.saved.clear()
    fallback = await pipeline.run(judge=[COVERED], writer=["no json"])
    assert "Ask the mainframe." in fallback.message
