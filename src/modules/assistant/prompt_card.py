"""Prompt card pipeline (R2.1 to R2.4, D-30 to D-34).

The code decides the order, and every AI call has one small job:

1. match score       code   which tool fits, and how much of the problem it covers
2. judge             1 AI   can the user close the gap?
3. gather resources  code   the tool's documents about the problem and the gap
4. card writer       1 AI   the parts of the card
5. verifier          code, then 1 AI

A full match skips to the run guide, no match stops after step 1, and both are free.
A card that fails step 5 is written once more, so one problem costs at most five calls.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable
from enum import StrEnum

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import IntegrationError, ProviderBusyError
from src.core.schemas import StrictModel
from src.integrations.llm.base import LLMProvider
from src.modules.assistant.adaptability import judge_adaptability
from src.modules.assistant.cache import cache_lookup, cache_write
from src.modules.assistant.card_generator import (
    PromptCard,
    part_a_steps,
    render_part_b,
    write_card,
)
from src.modules.assistant.card_resources import (
    ResourceDoc,
    ToolFacts,
    ToolResources,
    gather_resources,
    load_facts,
)
from src.modules.assistant.card_verifier import verify_card
from src.modules.assistant.diytool_guide import (
    card_message,
    no_match_message,
    not_bridgeable_message,
    run_guide_message,
)
from src.modules.assistant.run_guide import fallback_guide, template_guide, write_guide
from src.modules.assistant.structured_call import BadReplyError, Connect, StructuredLLM
from src.modules.platform.settings import OneStopSettings
from src.modules.platform.spend import CapExceededError, PersistedSpendGuard
from src.modules.retrieval.confidence import (
    MatchState,
    MatchThresholds,
    QueryEmbedder,
    RequirementScore,
    ToolMatch,
    find_best_tool,
    load_thresholds,
    score_to_state,
)

__all__ = ["Outcome", "PromptCardPipeline", "PromptCardResult"]

_logger = logging.getLogger(__name__)

MAX_CARD_TRIES = 2

# Raise this when results saved by older code or prompts must not be used any more.
_CACHE_VERSION = 2


class Outcome(StrEnum):
    """How the pipeline ended."""

    RUN_GUIDE = "run_guide"
    PROMPT_CARD = "prompt_card"
    NOT_BRIDGEABLE = "not_bridgeable"
    NO_MATCH = "no_match"
    CAP_REACHED = "cap_reached"
    FAILED = "failed"


class PromptCardResult(StrictModel):
    """What the user gets, and how it came about.

    ``message`` is the whole answer as one text.  The fields after ``card`` hold the same
    answer in parts, for the screen.
    """

    outcome: Outcome
    match_state: MatchState
    score_percent: int
    message: str
    tool_id: uuid.UUID | None = None
    tool_name: str | None = None
    requirements: list[RequirementScore] = Field(default_factory=list)
    missing_words: list[str] = Field(default_factory=list)
    card: PromptCard | None = None
    explanation: str | None = None
    guide: str | None = None
    your_steps: list[str] = Field(default_factory=list)
    paste_text: str | None = None
    contact: str | None = None
    partial_percent: int = 40
    full_percent: int = 80
    steps: list[str] = Field(default_factory=list)
    cached: bool = False


class _Run:
    """The state of one run: what is known so far and which steps were done."""

    def __init__(self, problem: str, space_id: uuid.UUID, can_see_restricted: bool) -> None:
        self.problem = problem
        self.space_id = space_id
        self.can_see_restricted = can_see_restricted
        self.steps = ["match_score"]
        self.used: list[ResourceDoc] = []
        self.asked_ai = False
        self.match: ToolMatch | None = None
        self.facts: ToolFacts | None = None
        self.state = MatchState.NONE
        self.score = 0.0
        self.thresholds = MatchThresholds()

    def result(
        self,
        outcome: Outcome,
        message: str,
        *,
        explanation: str | None = None,
        guide: str | None = None,
    ) -> PromptCardResult:
        return PromptCardResult(
            outcome=outcome,
            match_state=self.state,
            score_percent=round(self.score * 100),
            message=message,
            tool_id=self.facts.tool_id if self.facts else None,
            tool_name=self.facts.name if self.facts else None,
            requirements=self.match.requirements if self.match else [],
            missing_words=self.match.missing_words if self.match else [],
            explanation=explanation,
            guide=guide,
            contact=self.facts.maintainer_email if self.facts else None,
            partial_percent=round(self.thresholds.partial * 100),
            full_percent=round(self.thresholds.full * 100),
            steps=self.steps,
        )


class PromptCardPipeline:
    """Turns a problem into a run guide, a prompt card or an honest no.

    Args:
        connect: Opens a short database transaction.
        embedder: Model that made the vectors of the stored documents.
        make_provider: Creates the AI adapter; called only when the AI is needed.
        settings: Spend caps, provider and model.
    """

    def __init__(
        self,
        *,
        connect: Connect,
        embedder: QueryEmbedder,
        make_provider: Callable[[], LLMProvider],
        settings: OneStopSettings,
    ) -> None:
        """Keep the parts that every run uses."""
        self._connect = connect
        self._embedder = embedder
        self._make_provider = make_provider
        self._settings = settings

    async def run(
        self,
        problem: str,
        *,
        space_id: uuid.UUID,
        tool_id: uuid.UUID | None = None,
        can_see_restricted: bool = False,
        session_id: uuid.UUID | None = None,
    ) -> PromptCardResult:
        """Run the pipeline for one problem.

        Args:
            problem: The user's own words.
            space_id: Knowledge space to look in.
            tool_id: Look only at this tool.
            can_see_restricted: True for admins.
            session_id: Login session that the cost belongs to.
        """
        run = _Run(problem, space_id, can_see_restricted)
        async with self._connect() as conn:
            await self._match(conn, run, tool_id)
            if run.match is None or run.facts is None:
                return run.result(Outcome.NO_MATCH, no_match_message())
            if run.state is MatchState.FULL and (guide := template_guide(run.facts)):
                run.steps.append("run_guide")
                return run.result(
                    Outcome.RUN_GUIDE, run_guide_message(run.facts, guide), guide=guide
                )
            key = self._cache_key(run)
            if (saved := await _load(conn, key)) is not None:
                return saved

        provider = self._make_provider()
        llm = StructuredLLM(
            provider,
            PersistedSpendGuard.from_settings(self._settings),
            self._connect,
            provider_name=str(self._settings.llm_provider),
            model_name=self._model,
            session_id=session_id,
        )
        try:
            result = await self._with_ai(llm, run, run.match, run.facts)
        except CapExceededError:
            return run.result(
                Outcome.CAP_REACHED,
                "The spending limit for the AI is reached, so this has to wait. Please try again"
                " tomorrow or ask the 1Stop admin.",
            )
        except ProviderBusyError:
            return run.result(
                Outcome.FAILED, "This is taking longer than usual. Please try again in a minute."
            )
        except (IntegrationError, BadReplyError):
            _logger.exception("Prompt card pipeline stopped after %s", run.steps)
            return run.result(Outcome.FAILED, "Something went wrong with the AI. Please try again.")
        finally:
            aclose = getattr(provider, "aclose", None)
            if callable(aclose):
                await aclose()

        # The key does not say who asked, so nothing from restricted documents is saved.
        saveable = result.outcome is not Outcome.FAILED and run.asked_ai
        if saveable and not any(d.restricted for d in run.used):
            async with self._connect() as conn:
                chunks = list(dict.fromkeys(d.chunk_id for d in run.used))
                await cache_write(conn, space_id, key, result.model_dump_json(), chunks)
        return result

    @property
    def _model(self) -> str:
        return self._settings.llm_model or "llama3.2"

    async def _match(self, conn: AsyncConnection, run: _Run, tool_id: uuid.UUID | None) -> None:
        """Step 1: find the best tool; keep it only if it covers enough."""
        thresholds = run.thresholds = await load_thresholds(conn)
        match = await find_best_tool(
            conn,
            self._embedder,
            run.space_id,
            run.problem,
            tool_id=tool_id,
            can_see_restricted=run.can_see_restricted,
        )
        if match is None:
            return
        run.score = match.score(thresholds)
        run.state = score_to_state(run.score, thresholds)
        if run.state is MatchState.NONE:
            return
        run.match = match
        run.facts = await load_facts(conn, match.tool_id, can_see_restricted=run.can_see_restricted)
        run.used = list(run.facts.introduction)

    async def _with_ai(
        self, llm: StructuredLLM, run: _Run, match: ToolMatch, facts: ToolFacts
    ) -> PromptCardResult:
        """Steps 2 to 5."""
        if run.state is MatchState.FULL:
            return await self._run_guide(llm, run, facts)

        run.steps.append("adaptability_judge")
        verdict = await judge_adaptability(llm, run.problem, match, facts)
        run.asked_ai = True
        if verdict.complexity == "none":
            return await self._run_guide(llm, run, facts)
        if not verdict.bridgeable:
            return run.result(
                Outcome.NOT_BRIDGEABLE,
                not_bridgeable_message(facts, verdict.plain_explanation),
                explanation=verdict.plain_explanation,
            )

        resources = await self._gather(run, facts, [run.problem, verdict.gap])
        findings: list[str] = []
        for _ in range(MAX_CARD_TRIES):
            run.steps.append("card_writer")
            try:
                card = await write_card(llm, run.problem, verdict.gap, resources, findings=findings)
            except BadReplyError as exc:
                findings = [str(exc)]
                continue
            run.steps.append("verifier")
            findings = await verify_card(llm, run.problem, card, resources)
            if not findings:
                message = card_message(card, resources, verdict.plain_explanation)
                result = run.result(
                    Outcome.PROMPT_CARD, message, explanation=verdict.plain_explanation
                )
                return result.model_copy(
                    update={
                        "card": card,
                        "your_steps": part_a_steps(facts),
                        "paste_text": render_part_b(card, resources),
                    }
                )
        _logger.warning("No good prompt card for %s: %s", facts.name, findings)
        contact = facts.maintainer_email or "the 1Stop admin"
        return run.result(
            Outcome.FAILED,
            f"**{facts.name}** comes closest, but the instructions for changing it did not pass"
            f" our check, so we do not show them. Please ask {contact}.",
        )

    async def _run_guide(self, llm: StructuredLLM, run: _Run, facts: ToolFacts) -> PromptCardResult:
        """Return the run guide, written by the AI only when no template fits."""
        guide = template_guide(facts)
        if guide is None:
            resources = await self._gather(run, facts, [f"How to install and run {facts.name}"])
            guide = await write_guide(llm, resources)
            run.asked_ai = run.asked_ai or guide is not None
        run.steps.append("run_guide")
        guide = guide or fallback_guide(facts)
        return run.result(Outcome.RUN_GUIDE, run_guide_message(facts, guide), guide=guide)

    async def _gather(self, run: _Run, facts: ToolFacts, questions: list[str]) -> ToolResources:
        """Step 3: search the tool's documents."""
        run.steps.append("gather_resources")
        async with self._connect() as conn:
            resources = await gather_resources(
                conn,
                self._embedder,
                run.space_id,
                facts,
                questions,
                can_see_restricted=run.can_see_restricted,
            )
        run.used = resources.all_docs
        return resources

    def _cache_key(self, run: _Run) -> str:
        """Return a key that changes when the tool, its card, its score or the model does."""
        assert run.facts is not None and run.match is not None  # noqa: S101
        payload = {
            "kind": "prompt_card",
            "version": _CACHE_VERSION,
            "space": str(run.space_id),
            "problem": re.sub(r"\s+", " ", run.problem.lower()).strip(),
            "tool": str(run.facts.tool_id),
            "card_version": run.facts.card_version,
            "state": run.state,
            "scores": [r.score for r in run.match.requirements],
            "missing": run.match.missing_words,
            "model": f"{self._settings.llm_provider}/{self._model}",
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


async def _load(conn: AsyncConnection, key: str) -> PromptCardResult | None:
    """Return a saved result, unless its shape is from an older version."""
    saved = await cache_lookup(conn, key)
    if saved is None:
        return None
    try:
        return PromptCardResult.model_validate_json(saved.answer).model_copy(
            update={"cached": True}
        )
    except ValidationError:
        return None
