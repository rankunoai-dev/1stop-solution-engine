"""Everything the planner and the reviewer know while they work on one message.

The planner is the agent itself: it looks things up and writes drafts.  The reviewer checks
the drafts.  Both work on this one state, so nothing is kept in two places::

    PLANNING -> REVIEWING -> DONE
        ^           |
        +-----------+   with feedback

A draft that fails a fixed check goes back too, without a review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Generic, Literal, TypeVar

from src.integrations.llm.base import Message
from src.modules.assistant.agent_plan import KnownTool
from src.modules.assistant.structured_call import block
from src.modules.retrieval.hybrid import ChunkMatch
from src.modules.retrieval.ranking import ScoredChunk

__all__ = ["AgentState", "Draft", "Feedback", "Phase", "Section"]

Section = ChunkMatch | ScoredChunk
DraftT = TypeVar("DraftT")


class Phase(StrEnum):
    """Who is working."""

    PLANNING = "planning"
    REVIEWING = "reviewing"
    DONE = "done"


_NEXT = {
    Phase.PLANNING: {Phase.REVIEWING, Phase.DONE},
    Phase.REVIEWING: {Phase.PLANNING, Phase.DONE},
    Phase.DONE: set[Phase](),
}


@dataclass(frozen=True)
class Feedback:
    """Why a draft went back to the planner."""

    turn: int
    by: Literal["code", "reviewer"]
    problems: list[str]


@dataclass(frozen=True)
class Draft(Generic[DraftT]):
    """A draft that passed the fixed checks, with what the reviewer found wrong."""

    content: DraftT
    problems: list[str]


@dataclass
class AgentState(Generic[DraftT]):
    """The state of one message, from the question to the result."""

    start: str
    """The request, with the chat before it."""
    said: str
    """Everything the user wrote in this chat."""
    messages: list[Message]
    """The talk with the planner."""

    phase: Phase = Phase.PLANNING
    turn: int = 0
    reviews: int = 0
    feedback: list[Feedback] = field(default_factory=list)
    last_reviewed: Draft[DraftT] | None = None

    tools: dict[str, KnownTool] = field(default_factory=dict)
    """The tools that were read, by lower-case name."""
    sections: list[Section] = field(default_factory=list)
    """The sections that were shown; the first one is [1]."""
    looked_up: set[str] = field(default_factory=set)
    """The actions that were done, to notice repeats."""
    seen: list[str] = field(default_factory=list)
    """Every text the planner was shown.  The reviewer reads the same."""

    def move(self, phase: Phase) -> None:
        """Go to the next phase; a step that makes no sense is an error in the code."""
        if phase not in _NEXT[self.phase]:
            raise ValueError(f"The agent cannot go from {self.phase} to {phase}")
        self.phase = phase

    def tell_planner(self, text: str) -> None:
        """Add *text* for the planner; two user messages never follow each other."""
        if self.messages[-1].role == "user":
            text = f"{self.messages.pop().content}\n\n{text}"
        self.messages.append(Message(role="user", content=text))

    def show(self, result: str) -> None:
        """Show the planner what an action has found."""
        self.seen.append(result)
        self.tell_planner(result)

    def send_back(self, by: Literal["code", "reviewer"], problems: list[str]) -> None:
        """Return the draft to the planner with the reasons."""
        if self.phase is Phase.REVIEWING:
            self.move(Phase.PLANNING)
        self.feedback.append(Feedback(self.turn, by, problems))
        listed = "\n".join(f"- {p}" for p in problems)
        self.tell_planner(block("rejected", listed))

    @property
    def earlier_remarks(self) -> list[str]:
        """Return what the reviewer has already sent back in this turn."""
        return [p for f in self.feedback if f.by == "reviewer" for p in f.problems]
