"""Step 1 of the prompt card pipeline: what does the user really want to get done?

The AI turns the user's words into a goal and separate needs, before anything is
searched.  Greetings and background are dropped, typos and other words for the same
thing are put into plain terms, and "do not" stays a limit instead of a need.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from src.core.schemas import StrictModel
from src.modules.assistant.structured_call import StructuredLLM, block, load_prompt

__all__ = ["MAX_NEEDS", "Intent", "describe_request", "understand"]

MAX_NEEDS = 6
_MAX_TOKENS = 700

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)]
Need = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class Intent(StrictModel):
    """What the user wants, or the one question that has to be answered first."""

    clear: bool
    question: Text = ""
    goal: Text = ""
    needs: list[Need] = Field(default_factory=list, max_length=MAX_NEEDS)
    limits: list[Need] = Field(default_factory=list, max_length=MAX_NEEDS)

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.clear and not (self.goal and self.needs):
            raise ValueError("a clear request needs a goal and at least one need")
        if not self.clear and not self.question:
            raise ValueError("an unclear request needs a question")
        return self


async def understand(llm: StructuredLLM, problem: str) -> Intent:
    """Ask the AI once what *problem* means."""
    return await llm.ask(
        load_prompt("intent_v1.md"),
        block("problem", problem),
        Intent,
        purpose="judge",
        max_tokens=_MAX_TOKENS,
    )


def describe_request(problem: str, intent: Intent) -> str:
    """Return the user's words and what they were understood to mean, for the next steps."""
    needs = "\n".join(f"{n}. {need}" for n, need in enumerate(intent.needs, start=1))
    limits = "\n".join(f"{n}. {t}" for n, t in enumerate(intent.limits, start=1)) or "none"
    return (
        f"The user's own words:\n{problem}\n\nGoal: {intent.goal}\n\n"
        f"Needs:\n{needs}\n\nLimits the user set:\n{limits}"
    )
