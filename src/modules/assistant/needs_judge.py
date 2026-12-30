"""Step 3 of the prompt card pipeline: can our tools meet each need? (R2.2, D-31).

The AI gives one verdict per need.  A "yes" must quote the tool's documents, and the
code looks the quote up, so the AI cannot promise what no document says.  The code then
turns the verdicts into one result; the AI does not choose it.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from src.core.schemas import StrictModel
from src.modules.assistant.card_resources import ToolResources
from src.modules.assistant.structured_call import (
    BadReplyError,
    StructuredLLM,
    block,
    load_prompt,
)

__all__ = ["Judgement", "NeedStatus", "NeedVerdict", "Overall", "judge_needs", "overall"]

_MAX_TOKENS = 1500
_TRIES = 2

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=800)]


class NeedStatus(StrEnum):
    """How far our tools get with one need."""

    COVERED = "covered"
    PROMPT = "prompt"
    TOO_BIG = "too_big"
    NONE = "none"


class Blocker(StrEnum):
    """What makes a gap too big for a prompt."""

    NOTHING = ""
    NEW_SERVICE = "new_service"
    API_KEY = "api_key"
    NEW_DEPENDENCY = "new_dependency"
    NEW_FILE_TYPE = "new_file_type"
    REBUILD = "rebuild"


class NeedVerdict(StrictModel):
    """The verdict on one need."""

    need: int
    status: NeedStatus
    tool: Text = ""
    evidence: Text = ""
    how: Text = ""
    blocker: Blocker = Blocker.NOTHING


class LimitVerdict(StrictModel):
    """Whether one limit of the user is kept."""

    limit: int
    kept: bool


class Judgement(StrictModel):
    """The judge's whole answer."""

    verdicts: list[NeedVerdict] = Field(min_length=1)
    limits: list[LimitVerdict] = Field(default_factory=list)
    gap: Text = ""
    plain_explanation: Text = Field(min_length=1)


class Overall(StrEnum):
    """What the verdicts add up to."""

    READY = "ready"
    PROMPT = "prompt"
    TOO_BIG = "too_big"
    NONE = "none"


def overall(verdicts: list[NeedVerdict]) -> Overall:
    """Return the result for the whole request.

    A prompt card changes one tool, so gaps in two tools count as too big.
    """
    statuses = {v.status for v in verdicts}
    if statuses == {NeedStatus.COVERED}:
        return Overall.READY
    if statuses == {NeedStatus.NONE}:
        return Overall.NONE
    if statuses <= {NeedStatus.COVERED, NeedStatus.PROMPT}:
        changed = {v.tool for v in verdicts if v.status is NeedStatus.PROMPT}
        return Overall.PROMPT if len(changed) == 1 else Overall.TOO_BIG
    return Overall.TOO_BIG


def _plain(text: str) -> str:
    """Return *text* without layout, so a quote is found across line breaks and marks."""
    return " ".join(re.sub(r"[`*_#|>\"“”]|(?:^|\s)-\s", " ", text).lower().split()).strip(" .,;:")


def _problems(
    judgement: Judgement, needs: int, limits: int, tools: dict[str, ToolResources]
) -> list[str]:
    """Return what is wrong with the answer, as far as code can tell."""
    problems = []
    if sorted(v.need for v in judgement.verdicts) != list(range(1, needs + 1)):
        problems.append(f"Give exactly one verdict for each of the needs 1 to {needs}.")
    if sorted(v.limit for v in judgement.limits) != list(range(1, limits + 1)):
        problems.append(f"Say for each of the {limits} limits whether it is kept.")
    broken = [str(v.limit) for v in judgement.limits if not v.kept]
    if broken and all(v.status is NeedStatus.COVERED for v in judgement.verdicts):
        problems.append(
            f"Limit {', '.join(broken)} is not kept, so the need that breaks it is not covered."
        )
    for verdict in judgement.verdicts:
        if verdict.status is NeedStatus.TOO_BIG and verdict.blocker is Blocker.NOTHING:
            problems.append(
                f"Need {verdict.need}: name the blocker that makes it too big. If there is none,"
                " it is 'prompt'."
            )
        if verdict.status is NeedStatus.PROMPT and verdict.blocker is not Blocker.NOTHING:
            problems.append(f"Need {verdict.need}: with a blocker it is 'too_big'.")
        # A need that is too big may belong to no tool at all.
        nameless = verdict.status is NeedStatus.TOO_BIG and not verdict.tool
        if verdict.status is NeedStatus.NONE or nameless:
            continue
        tool = tools.get(verdict.tool)
        if tool is None:
            problems.append(f"Need {verdict.need}: there is no tool called '{verdict.tool}'.")
        elif verdict.status is NeedStatus.COVERED:
            quote = _plain(verdict.evidence)
            known = _plain(f"{tool.text}\n{tool.facts.card.model_dump_json()}")
            if not quote or quote not in known:
                problems.append(
                    f"Need {verdict.need}: the evidence is not an exact quote from the documents"
                    f" of {verdict.tool}. Quote them word for word, or do not call it covered."
                )
    if any(v.status is NeedStatus.PROMPT for v in judgement.verdicts) and not judgement.gap:
        problems.append("Say in 'gap' what exactly is missing.")
    return problems


async def judge_needs(
    llm: StructuredLLM, request: str, needs: int, limits: int, candidates: list[ToolResources]
) -> Judgement:
    """Return a verdict for every need; ask once more if the first answer does not hold up.

    Args:
        llm: The AI.
        request: The user's words and the needs, numbered from 1.
        needs: How many needs there are.
        limits: How many limits there are.
        candidates: The tools that the search found, with their documents.

    Raises:
        BadReplyError: Both answers were wrong, so nothing can be promised.
    """
    tools = {c.facts.name: c for c in candidates}
    parts = [block("problem", request)]
    for tool in candidates:
        documents = "\n\n".join(f"File: {d.path}\n{d.text}" for d in tool.all_docs)
        parts.append(
            block(
                "tool",
                f"Name: {tool.facts.name}\nTool card: {tool.facts.card.model_dump_json()}\n\n"
                f"Documents:\n{documents}",
            )
        )
    problems: list[str] = []
    for _ in range(_TRIES):
        asked = list(parts)
        if problems:
            listed = "\n".join(f"- {p}" for p in problems)
            asked.append(f"Your last answer was rejected. Fix this:\n{block('findings', listed)}")
        try:
            judgement = await llm.ask(
                load_prompt("needs_judge_v1.md"),
                "\n\n".join(asked),
                Judgement,
                purpose="judge",
                max_tokens=_MAX_TOKENS,
            )
        except BadReplyError as exc:
            problems = [str(exc)]
            continue
        problems = _problems(judgement, needs, limits, tools)
        if not problems:
            judgement.verdicts.sort(key=lambda v: v.need)
            return judgement
    raise BadReplyError(f"No verdict that holds up: {'; '.join(problems)}"[:500])
