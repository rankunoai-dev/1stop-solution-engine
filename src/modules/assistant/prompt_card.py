"""Prompt card pipeline (R2.1 to R2.4, D-30 to D-34).

The code decides the order, and every AI call has one small job:

1. understand        1 AI   the goal, the separate needs and the limits
2. find tools        code   the few tools whose documents fit the needs best
3. needs judge       1 AI   per need: covered, a prompt can add it, too big, or no tool
4. quick prompt      1 AI   one prompt for the user's own file, when a chat can close the gap
   card writer       1 AI   otherwise a card that changes the tool
5. verifier          code, then 1 AI, only for a card that changes the tool

The result follows from the verdicts by a fixed rule (``needs_judge.overall``).  Steps 3 to
5 are tried twice at most, so one problem costs at most seven calls, and most cost two.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from enum import StrEnum

import sqlalchemy as sa
from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import IntegrationError, ProviderBusyError
from src.core.schemas import StrictModel
from src.integrations.llm.base import LLMProvider
from src.modules.assistant.cache import cache_lookup, cache_write
from src.modules.assistant.card_generator import (
    PromptCard,
    part_a_steps,
    render_part_b,
    write_card,
)
from src.modules.assistant.card_resources import (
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
    quick_message,
    run_guide_message,
)
from src.modules.assistant.intent import Intent, describe_request, understand
from src.modules.assistant.needs_judge import (
    ChatWith,
    Judgement,
    NeedStatus,
    Overall,
    closed_in_chat,
    judge_needs,
    overall,
)
from src.modules.assistant.quick_prompt import is_skill, quick_steps, write_quick_prompt
from src.modules.assistant.run_guide import fallback_guide, template_guide, write_guide
from src.modules.assistant.structured_call import BadReplyError, Connect, StructuredLLM
from src.modules.platform.settings import OneStopSettings
from src.modules.platform.spend import CapExceededError, PersistedSpendGuard
from src.modules.platform.tables import t_documents, t_tool_cards, t_tools
from src.modules.retrieval.tool_search import QueryEmbedder, find_tools

__all__ = ["NeedResult", "Outcome", "PromptCardPipeline", "PromptCardResult", "ToolGuide"]

_logger = logging.getLogger(__name__)

MAX_CARD_TRIES = 2

# Raise this when results saved by older code or prompts must not be used any more.
_CACHE_VERSION = 5


class Outcome(StrEnum):
    """How the pipeline ended."""

    RUN_GUIDE = "run_guide"
    PROMPT_CARD = "prompt_card"
    NOT_BRIDGEABLE = "not_bridgeable"
    NO_MATCH = "no_match"
    UNCLEAR = "unclear"
    CAP_REACHED = "cap_reached"
    FAILED = "failed"


class NeedResult(StrictModel):
    """One thing the user needs, and how far our tools get with it."""

    text: str
    status: NeedStatus
    tool_name: str | None = None
    evidence: str | None = None
    how: str | None = None
    reason: str | None = None


class ToolGuide(StrictModel):
    """How to run one tool."""

    tool_name: str
    guide: str


class PromptCardResult(StrictModel):
    """What the user gets, and how it came about.

    ``message`` is the whole answer as one text.  The other fields hold the same answer in
    parts, for the screen.
    """

    outcome: Outcome
    message: str
    goal: str | None = None
    needs: list[NeedResult] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    explanation: str | None = None
    tool_id: uuid.UUID | None = None
    tool_name: str | None = None
    contact: str | None = None
    guides: list[ToolGuide] = Field(default_factory=list)
    card: PromptCard | None = None
    your_steps: list[str] = Field(default_factory=list)
    paste_text: str | None = None
    you_should_see: str | None = None
    steps: list[str] = Field(default_factory=list)
    cached: bool = False


class _Run:
    """The state of one run: what is known so far and which steps were done."""

    def __init__(
        self,
        problem: str,
        space_id: uuid.UUID,
        tool_id: uuid.UUID | None,
        can_see_restricted: bool,
    ) -> None:
        self.problem = problem
        self.space_id = space_id
        self.tool_id = tool_id
        self.can_see_restricted = can_see_restricted
        self.steps: list[str] = []
        self.intent: Intent | None = None
        self.needs: list[NeedResult] = []
        self.candidates: list[ToolResources] = []
        self.explanation: str | None = None
        self.main: ToolFacts | None = None

    def result(
        self, outcome: Outcome, message: str, *, guides: list[ToolGuide] | None = None
    ) -> PromptCardResult:
        return PromptCardResult(
            outcome=outcome,
            message=message,
            goal=self.intent.goal or None if self.intent else None,
            needs=self.needs,
            limits=self.intent.limits if self.intent else [],
            explanation=self.explanation,
            tool_id=self.main.tool_id if self.main else None,
            tool_name=self.main.name if self.main else None,
            contact=self.main.maintainer_email if self.main else None,
            guides=guides or [],
            steps=self.steps,
        )


class PromptCardPipeline:
    """Turns a problem into a run guide, a prompt card, a question or an honest no.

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
        run = _Run(problem, space_id, tool_id, can_see_restricted)
        async with self._connect() as conn:
            key = await self._cache_key(conn, run)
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
            result = await self._steps(llm, run)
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
        used = [d for candidate in run.candidates for d in candidate.all_docs]
        if result.outcome is not Outcome.FAILED and not any(d.restricted for d in used):
            async with self._connect() as conn:
                chunks = list(dict.fromkeys(d.chunk_id for d in used))
                await cache_write(conn, space_id, key, result.model_dump_json(), chunks)
        return result

    @property
    def _model(self) -> str:
        return self._settings.llm_model or "llama3.2"

    async def _steps(self, llm: StructuredLLM, run: _Run) -> PromptCardResult:
        """Do the steps in their fixed order and stop as soon as the answer is known."""
        run.steps.append("understand")
        run.intent = intent = await understand(llm, run.problem)
        if not intent.clear:
            return run.result(Outcome.UNCLEAR, intent.question)

        run.steps.append("find_tools")
        await self._find(run, intent.needs)
        if not run.candidates:
            run.needs = [NeedResult(text=n, status=NeedStatus.NONE) for n in intent.needs]
            return run.result(Outcome.NO_MATCH, no_match_message())

        run.steps.append("needs_judge")
        request = describe_request(run.problem, intent)
        judgement = await judge_needs(
            llm, request, len(intent.needs), len(intent.limits), run.candidates
        )
        self._keep(run, intent, judgement)
        verdict = overall(judgement.verdicts)
        if verdict is Overall.NONE or run.main is None:
            return run.result(Outcome.NO_MATCH, no_match_message())
        if verdict is Overall.PROMPT and closed_in_chat(judgement.verdicts):
            return await self._quick(llm, run, request, judgement)
        if verdict is Overall.PROMPT:
            return await self._card(llm, run, request, judgement)

        # Also with a gap that is too big, the user can already use what is there.
        covered = [n.tool_name for n in run.needs if n.status is NeedStatus.COVERED]
        guides = await self._guides(llm, run, covered)
        if verdict is Overall.READY:
            return run.result(Outcome.RUN_GUIDE, run_guide_message(guides), guides=guides)
        return run.result(
            Outcome.NOT_BRIDGEABLE,
            not_bridgeable_message(run.main, judgement.plain_explanation, guides),
            guides=guides,
        )

    async def _find(self, run: _Run, needs: list[str]) -> None:
        """Step 2: collect the tools worth judging, with their documents on the needs."""
        async with self._connect() as conn:
            if run.tool_id is not None:
                found = [run.tool_id]
            else:
                found = await find_tools(
                    conn,
                    self._embedder,
                    run.space_id,
                    needs,
                    can_see_restricted=run.can_see_restricted,
                )
            for tool_id in found:
                facts = await load_facts(conn, tool_id, can_see_restricted=run.can_see_restricted)
                tool = await gather_resources(
                    conn,
                    self._embedder,
                    run.space_id,
                    facts,
                    needs,
                    can_see_restricted=run.can_see_restricted,
                )
                if tool.all_docs:
                    run.candidates.append(tool)

    @staticmethod
    def _keep(run: _Run, intent: Intent, judgement: Judgement) -> None:
        """Remember the verdicts and choose the tool that the answer is about.

        That is the tool with the gap, because its maintainer is the one to ask.
        """
        run.explanation = judgement.plain_explanation
        run.needs = [
            NeedResult(
                text=intent.needs[v.need - 1],
                status=v.status,
                tool_name=v.tool or None if v.status is not NeedStatus.NONE else None,
                evidence=v.evidence or None if v.status is NeedStatus.COVERED else None,
                how=v.how or None if v.status is NeedStatus.COVERED else None,
                reason=v.reason if v.status is NeedStatus.TOO_BIG else None,
            )
            for v in judgement.verdicts
        ]
        by_name = {c.facts.name: c.facts for c in run.candidates}
        for status in (NeedStatus.PROMPT, NeedStatus.TOO_BIG, NeedStatus.COVERED):
            for need in run.needs:
                if need.status is status and need.tool_name:
                    run.main = by_name[need.tool_name]
                    return

    async def _quick(
        self, llm: StructuredLLM, run: _Run, request: str, judgement: Judgement
    ) -> PromptCardResult:
        """Step 4: one prompt for a chat.  A tool runs first only when its result is needed."""
        assert run.main is not None  # noqa: S101
        by_name = {c.facts.name: c for c in run.candidates}
        first = [
            v
            for v in judgement.verdicts
            if v.chat_with is not ChatWith.USERS_FILE and not is_skill(by_name[v.tool])
        ]
        run_first = list(dict.fromkeys(v.tool for v in first))
        run.steps.append("quick_prompt")
        tool = by_name[run.main.name]
        written = await write_quick_prompt(
            llm,
            request,
            judgement.gap,
            tool,
            run_first=run_first,
            done=[
                n.text
                for n in run.needs
                if n.status is NeedStatus.COVERED and n.tool_name in run_first
            ],
        )
        guides = await self._guides(llm, run, run_first)
        steps = quick_steps(tool, run_first)
        message = quick_message(judgement.plain_explanation, steps, written, guides)
        return run.result(Outcome.PROMPT_CARD, message, guides=guides).model_copy(
            update={
                "your_steps": steps,
                "paste_text": written.prompt,
                "you_should_see": written.you_should_see,
            }
        )

    async def _card(
        self, llm: StructuredLLM, run: _Run, request: str, judgement: Judgement
    ) -> PromptCardResult:
        """Steps 4 and 5: write the card and check it."""
        assert run.main is not None  # noqa: S101
        facts = run.main
        resources = next(c for c in run.candidates if c.facts.tool_id == facts.tool_id)
        findings: list[str] = []
        for _ in range(MAX_CARD_TRIES):
            run.steps.append("card_writer")
            try:
                card = await write_card(llm, request, judgement.gap, resources, findings=findings)
            except BadReplyError as exc:
                findings = [str(exc)]
                continue
            run.steps.append("verifier")
            findings = await verify_card(llm, request, card, resources)
            if not findings:
                message = card_message(card, resources, judgement.plain_explanation)
                return run.result(Outcome.PROMPT_CARD, message).model_copy(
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

    async def _guides(
        self, llm: StructuredLLM, run: _Run, names: Sequence[str | None]
    ) -> list[ToolGuide]:
        """Return how to run each of the named tools, each one once."""
        guides = []
        for name in dict.fromkeys(names):
            tool = next(c for c in run.candidates if c.facts.name == name)
            guide = template_guide(tool.facts) or await write_guide(llm, tool)
            guides.append(
                ToolGuide(tool_name=tool.facts.name, guide=guide or fallback_guide(tool.facts))
            )
        if guides:
            run.steps.append("run_guide")
        return guides

    async def _cache_key(self, conn: AsyncConnection, run: _Run) -> str:
        """Return a key that changes when a tool, a card, a document or the model does."""
        in_space = sa.select(t_tools.c.id).where(t_tools.c.space_id == run.space_id)
        cards = await conn.execute(
            sa.select(sa.func.count(), sa.func.sum(t_tool_cards.c.version)).where(
                t_tool_cards.c.tool_id.in_(in_space)
            )
        )
        documents = await conn.execute(
            sa.select(
                sa.func.md5(
                    sa.func.string_agg(
                        sa.cast(t_documents.c.current_version_id, sa.Text),
                        sa.literal_column("',' ORDER BY id"),
                    )
                )
            ).where(t_documents.c.space_id == run.space_id, ~t_documents.c.is_deleted)
        )
        payload = {
            "kind": "prompt_card",
            "version": _CACHE_VERSION,
            "space": str(run.space_id),
            "problem": re.sub(r"\s+", " ", run.problem.lower()).strip(),
            "tool": str(run.tool_id),
            "cards": [str(v) for v in cards.one()],
            "documents": str(documents.scalar_one()),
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
