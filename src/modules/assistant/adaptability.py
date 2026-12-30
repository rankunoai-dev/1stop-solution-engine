"""Adaptability judge: can the user close the gap without a developer? (R2.2, D-31)."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from src.core.schemas import StrictModel
from src.modules.assistant.card_resources import ToolFacts
from src.modules.assistant.structured_call import StructuredLLM, block, load_prompt
from src.modules.retrieval.confidence import ToolMatch

__all__ = ["AdaptabilityResult", "judge_adaptability"]

_MAX_TOKENS = 600


class AdaptabilityResult(StrictModel):
    """The judge's answer."""

    bridgeable: bool
    complexity: Literal["none", "prompt_only", "config", "code_small", "too_complex"]
    gap: str = ""
    plain_explanation: str = Field(min_length=1)

    @model_validator(mode="after")
    def _agrees_with_itself(self) -> Self:
        if self.bridgeable == (self.complexity == "too_complex"):
            raise ValueError("bridgeable must be false for too_complex and true otherwise")
        if not self.gap.strip() and self.complexity != "none":
            raise ValueError("gap must say what is missing")
        return self


async def judge_adaptability(
    llm: StructuredLLM, problem: str, match: ToolMatch, facts: ToolFacts
) -> AdaptabilityResult:
    """Ask the judge once."""
    covered = "\n".join(f"- {r.text}: {round(r.score * 100)}%" for r in match.requirements)
    unknown = ", ".join(match.missing_words) or "none"
    documents = "\n\n".join(d.text for d in facts.introduction)
    user = "\n\n".join(
        [
            block("problem", problem),
            "How much of each requirement the search found in the tool's documents:\n"
            + block("problem", covered),
            f"Words of the problem that the documents never mention: {unknown}",
            block("tool", f"{facts.name}\n{facts.card.model_dump_json(indent=1)}"),
            block("doc", documents),
        ]
    )
    return await llm.ask(
        load_prompt("adaptability_judge_v1.md"),
        user,
        AdaptabilityResult,
        purpose="judge",
        max_tokens=_MAX_TOKENS,
    )
