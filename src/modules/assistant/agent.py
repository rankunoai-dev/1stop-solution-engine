"""The chat agent: the AI picks its own next action until it has an answer or a plan.

The code runs the action, shows the result to the AI and asks for the next one.  It does not
know the order of the work.  It only sets the limits: which actions exist, how many there may
be, what they may cost, which documents the user may see, and which plans are refused.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Literal

import sqlalchemy as sa
from pydantic import Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.schemas import StrictModel
from src.integrations.llm.base import Message
from src.modules.assistant.agent_plan import KnownTool, Plan, PlanView, plan_problems, plan_view
from src.modules.assistant.agent_state import AgentState, Draft, Phase, Section
from src.modules.assistant.citations import parse_citation_labels, renumber_citations
from src.modules.assistant.reviewer import NOT_REVIEWED, review
from src.modules.assistant.structured_call import (
    BadReplyError,
    Connect,
    StructuredLLM,
    block,
    load_prompt,
)
from src.modules.assistant.tool_facts import load_facts
from src.modules.platform.tables import t_tools
from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search
from src.modules.retrieval.ranking import RankingWeights, doc_cap, rank_chunks
from src.modules.retrieval.tool_search import QueryEmbedder, find_tools

__all__ = ["MAX_ACTIONS", "MAX_REVIEWS", "Activity", "Agent", "AgentResult", "AgentStuckError"]

MAX_ACTIONS = 10
MAX_REVIEWS = 3
_MAX_TOKENS = 2500
_SEARCH_SECTIONS = 6
_MIN_SIMILARITY = 0.35
_MAX_LABELS = 99  # A citation marker has at most two digits.
_MAX_EARLIER_CHARS = 3000

_LAST_ACTION = "This is your last action. End your turn now with answer, ask_user or plan."

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class AgentStuckError(Exception):
    """The agent used all its actions without a result that passes the checks."""


class ActionKind(StrEnum):
    """Everything the agent can do."""

    FIND_TOOLS = "find_tools"
    READ_TOOL = "read_tool"
    SEARCH_DOCS = "search_docs"
    ASK_USER = "ask_user"
    ANSWER = "answer"
    PLAN = "plan"


_ENDINGS = {ActionKind.ASK_USER, ActionKind.ANSWER, ActionKind.PLAN}


class Action(StrictModel):
    """One reply of the AI."""

    action: ActionKind
    say: Short = ""
    needs: list[Short] = Field(default_factory=list, max_length=8)
    tool: Short = ""
    query: Short = ""
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=6000)] = ""
    basis: Literal["sources", "general", "not_found"] = "sources"
    plan: Plan | None = None

    @property
    def key(self) -> str:
        """Return the action without its words for the user, to notice repeats."""
        return self.model_dump_json(exclude={"say"})


@dataclass(frozen=True)
class Activity:
    """Something the agent did, in words for the user."""

    kind: str
    text: str


@dataclass(frozen=True)
class AgentResult:
    """How the agent ended its turn."""

    kind: Literal["ask_user", "answer", "plan"]
    text: str = ""
    plan: PlanView | None = None
    abstained: bool = False
    cited: list[Section] = field(default_factory=list)
    """The cited sections; the first one is [1] in the text."""


class Agent:
    """Works on one message of a chat.

    Args:
        llm: The AI, with the spend caps around it.
        connect: Opens a short database transaction.
        embedder: Turns a search into a vector.
        space_id: The knowledge space of the user.
        scope_tool_id: The only tool that may be used, if the user picked one.
        can_see_restricted: Whether the user may see restricted documents.
    """

    def __init__(
        self,
        llm: StructuredLLM,
        connect: Connect,
        embedder: QueryEmbedder,
        *,
        space_id: uuid.UUID,
        scope_tool_id: uuid.UUID | None = None,
        can_see_restricted: bool = False,
    ) -> None:
        """Start with an empty memory."""
        self._llm = llm
        self._connect = connect
        self._embedder = embedder
        self._space_id = space_id
        self._scope = scope_tool_id
        self._restricted = can_see_restricted
        self.state: AgentState[Action] | None = None
        """What is known so far; None before ``run``."""

    @property
    def _now(self) -> AgentState[Action]:
        if self.state is None:
            raise RuntimeError("The agent has not started")
        return self.state

    async def run(
        self, request: str, earlier: list[Message]
    ) -> AsyncGenerator[Activity | AgentResult, None]:
        """Yield what the agent does, and its result at the end.

        Args:
            request: The user's message.
            earlier: The questions and answers before it.

        Raises:
            AgentStuckError: No draft passed the fixed checks after ``MAX_ACTIONS`` actions.
            CapExceededError: A spend cap or the kill switch stops the agent.
            IntegrationError: The AI provider failed.
        """
        start = await self._start(request, earlier)
        self.state = state = AgentState[Action](
            start=start,
            said="\n".join([*(m.content for m in earlier if m.role == "user"), request]),
            messages=[
                Message(role="system", content=load_prompt("agent_v1.md")),
                Message(role="user", content=start),
            ],
        )
        while state.turn < MAX_ACTIONS:
            state.turn += 1
            if state.turn == MAX_ACTIONS:
                state.tell_planner(_LAST_ACTION)
            try:
                action, reply = await self._llm.ask(
                    state.messages, Action, purpose="answer", max_tokens=_MAX_TOKENS
                )
            except BadReplyError as exc:
                state.send_back("code", [str(exc)])
                continue
            state.messages.append(Message(role="assistant", content=reply))

            if action.action not in _ENDINGS:
                yield Activity(action.action, action.say or "Looking further.")
                state.show(await self._act(action))
                continue
            if problems := self._refuse(action):
                state.send_back("code", problems)
                yield Activity("check", "A check found a mistake in my draft. I am fixing it.")
                continue
            if action.action is ActionKind.ASK_USER:
                yield self._finish(Draft(action, []))
                return

            state.move(Phase.REVIEWING)
            yield Activity("review", "The reviewer is checking the draft against the documents.")
            state.reviews += 1
            problems = await review(self._llm, state, _to_check(action))
            state.last_reviewed = Draft(action, problems)
            # What is still wrong after the last review is shown to the user.
            if not problems or problems == [NOT_REVIEWED] or state.reviews == MAX_REVIEWS:
                break
            state.send_back("reviewer", problems)
            yield Activity("check", f"The reviewer sent it back: {problems[0]}")
        if state.last_reviewed is None:
            raise AgentStuckError
        yield self._finish(state.last_reviewed)

    async def _start(self, request: str, earlier: list[Message]) -> str:
        parts = []
        if earlier:
            who = {"user": "User", "assistant": "You"}
            talk = "\n\n".join(
                f"{who.get(m.role, m.role)}: {m.content[:_MAX_EARLIER_CHARS]}" for m in earlier
            )
            parts.append(block("earlier", talk))
        if self._scope is not None:
            async with self._connect() as conn:
                name = await conn.scalar(
                    sa.select(t_tools.c.name).where(t_tools.c.id == self._scope)
                )
            parts.append(f"The user picked one tool: {name}. The other tools cannot be used.")
        return "\n\n".join([*parts, block("request", request)])

    # -- Actions -----------------------------------------------------------

    async def _act(self, action: Action) -> str:
        """Run one action and return what the AI gets to see."""
        if action.key in self._now.looked_up:
            return block("result", "You already did this. Use the result from before.")
        self._now.looked_up.add(action.key)
        if action.action is ActionKind.FIND_TOOLS:
            return await self._find_tools([n for n in action.needs if n])
        if action.action is ActionKind.READ_TOOL:
            return await self._read_tool(action.tool)
        return await self._search_docs(action.query, action.tool)

    async def _find_tools(self, needs: list[str]) -> str:
        if not needs:
            return block("result", "Say in 'needs' what the tools should do.")
        async with self._connect() as conn:
            if self._scope is not None:
                found = [self._scope]
            else:
                found = await find_tools(
                    conn,
                    self._embedder,
                    self._space_id,
                    needs,
                    can_see_restricted=self._restricted,
                )
            rows = await conn.execute(
                sa.select(t_tools.c.id, t_tools.c.name, t_tools.c.summary).where(
                    t_tools.c.id.in_(found)
                )
            )
            about = {row.id: f"- {row.name}: {row.summary or 'no summary'}" for row in rows}
        if not about:
            return block("result", "No tool comes close to any of these needs.")
        lines = [about[tool_id] for tool_id in found if tool_id in about]
        return block(
            "result",
            "\n".join(["The closest tools. Close words do not mean that they can do it:", *lines]),
        )

    async def _read_tool(self, name: str) -> str:
        async with self._connect() as conn:
            tool_id = await self._tool_id(conn, name)
            if tool_id is None:
                return block("result", f"There is no tool called '{name}' that you can use.")
            facts = await load_facts(conn, tool_id, can_see_restricted=self._restricted)
        tool = self._now.tools.setdefault(facts.name.lower(), KnownTool(facts))
        for section in self._now.sections:
            if section.tool_id == tool_id:
                tool.add(section.text)
        kind = (
            "a Claude skill, used inside a chat"
            if tool.is_skill
            else "already running at its link. Commands in its documents are for developers only"
        )
        card = facts.card.model_dump_json(indent=1, exclude={"entry_points", "stack", "how_to_run"})
        parts = [block("tool", f"{facts.name} is {kind}.\n{card}")]
        return "\n\n".join([*parts, *self._show(list(facts.introduction), {tool_id: facts.name})])

    async def _search_docs(self, query: str, name: str) -> str:
        if not query:
            return block("result", "Say in 'query' what to look for.")
        [vector] = await asyncio.to_thread(self._embedder.embed, [query])
        async with self._connect() as conn:
            tool_id = self._scope
            if name:
                tool_id = await self._tool_id(conn, name)
                if tool_id is None:
                    return block("result", f"There is no tool called '{name}' that you can use.")
            matches = await hybrid_search(
                conn,
                RetrievalParams(
                    space_id=self._space_id,
                    query=query,
                    query_vector=vector,
                    tool_id=tool_id,
                    include_catalog=tool_id is None,
                    can_see_restricted=self._restricted,
                    min_cosine_similarity=_MIN_SIMILARITY,
                ),
            )
            found = rank_chunks(
                matches,
                RankingWeights(),
                scope_tool_id=tool_id,
                per_doc_cap=doc_cap(matches, tool_id, _SEARCH_SECTIONS),
                top_k=_SEARCH_SECTIONS,
            )
            rows = await conn.execute(
                sa.select(t_tools.c.id, t_tools.c.name).where(
                    t_tools.c.id.in_({c.tool_id for c in found})
                )
            )
            names = {row.id: str(row.name) for row in rows}
        shown = self._show(list(found), names)
        return "\n\n".join(shown) or block("result", "Nothing found. Try other words.")

    async def _tool_id(self, conn: AsyncConnection, name: str) -> uuid.UUID | None:
        """Return the tool with this name, if the user may use it in this chat."""
        query = sa.select(t_tools.c.id).where(
            t_tools.c.space_id == self._space_id,
            t_tools.c.status == "active",
            sa.func.lower(t_tools.c.name) == name.lower(),
        )
        if self._scope is not None:
            query = query.where(t_tools.c.id == self._scope)
        found: uuid.UUID | None = await conn.scalar(query)
        return found

    def _show(self, sections: list[Section], names: dict[uuid.UUID, str]) -> list[str]:
        """Return the sections as numbered blocks; a section keeps its number."""
        shown = []
        for section in sections:
            known = [s.chunk_id for s in self._now.sections]
            if section.chunk_id in known:
                number = known.index(section.chunk_id) + 1
            elif len(known) < _MAX_LABELS:
                self._now.sections.append(section)
                number = len(self._now.sections)
            else:
                continue
            name = names.get(section.tool_id, "")
            if (tool := self._now.tools.get(name.lower())) is not None:
                tool.add(section.text)
            place = " > ".join([section.path, *section.heading_path])
            shown.append(block("doc", f"[{number}] {name}, {place}\n{section.text}"))
        return shown

    # -- The end of the turn -------------------------------------------------

    def _refuse(self, action: Action) -> list[str]:
        """Return why the turn cannot end like this; nothing if it can."""
        if action.action is ActionKind.PLAN:
            if action.plan is None:
                return ["Put the plan in 'plan'."]
            if not self._now.looked_up:
                return ["Look for a tool before you make a plan."]
            return plan_problems(action.plan, self._now.said, self._now.tools)
        if not action.text:
            return ["Put the words for the user in 'text'."]
        if action.action is ActionKind.ASK_USER:
            return []
        if action.basis == "not_found" and not self._now.looked_up:
            return ["Search before you say that something is not there."]
        if action.basis == "sources" and not self._cited(action.text):
            return ["Cite the sections that you used, like [1], or use another 'basis'."]
        return []

    def _cited(self, text: str) -> list[int]:
        return [n for n in parse_citation_labels(text) if 1 <= n <= len(self._now.sections)]

    def _finish(self, draft: Draft[Action]) -> AgentResult:
        self._now.move(Phase.DONE)
        action, doubts = draft.content, draft.problems
        if action.action is ActionKind.PLAN and action.plan is not None:
            return AgentResult("plan", plan=plan_view(action.plan, self._now.tools, doubts))
        if action.action is ActionKind.ASK_USER:
            return AgentResult("ask_user", action.text)
        labels = self._cited(action.text)
        # The user sees [1], [2], [3], not the numbers of everything that was read.
        new_labels = {old: n for n, old in enumerate(labels, start=1)}
        text = renumber_citations(action.text, new_labels)
        return AgentResult(
            "answer",
            "\n\n".join([text, *(f"Please check: {doubt}" for doubt in doubts)]),
            abstained=action.basis == "not_found",
            cited=[self._now.sections[n - 1] for n in labels],
        )


def _to_check(action: Action) -> str:
    """Return what the reviewer reads: the plan as data, or the answer as text."""
    return action.plan.model_dump_json(indent=1) if action.plan is not None else action.text
