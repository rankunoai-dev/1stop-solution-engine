"""Step 3 of the prompt card pipeline: can our tools meet each need? (R2.2, D-31).

The AI only states facts per need: a tool does it, there is a gap, or no tool fits, and
what the gap needs from outside the tool.  A "yes" must quote the tool's documents, and
the code looks the quote up.  The code decides what is too big and what the result is.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from src.core.schemas import StrictModel
from src.modules.assistant.card_resources import ToolResources
from src.modules.assistant.structured_call import (
    BadReplyError,
    StructuredLLM,
    block,
    load_prompt,
)

__all__ = [
    "ChatWith",
    "Judgement",
    "NeedStatus",
    "NeedVerdict",
    "Overall",
    "closed_in_chat",
    "judge_needs",
    "overall",
]

_MAX_TOKENS = 1500
_TRIES = 2

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=800)]


class NeedStatus(StrEnum):
    """How far our tools get with one need."""

    COVERED = "covered"
    PROMPT = "prompt"
    TOO_BIG = "too_big"
    NONE = "none"


class Fit(StrEnum):
    """What the AI says about one need."""

    DOES_IT = "does_it"
    GAP = "gap"
    NONE = "none"


class ChatWith(StrEnum):
    """What an AI chat would need to do the job without any change to a tool."""

    USERS_FILE = "users_file"
    TOOL_RESULT = "tool_result"
    NOT_POSSIBLE = ""


class Outside(StrictModel):
    """Something the tool would need that it does not have today."""

    kind: Literal["service", "account", "library", "file_type"]
    name: Text


class NeedVerdict(StrictModel):
    """What the AI says about one need.  ``status`` is worked out from it by code."""

    need: int
    tool: Text = ""
    change: Text = ""
    outside: list[Outside] = Field(default_factory=list)
    chat_with: ChatWith = ChatWith.NOT_POSSIBLE
    fit: Fit
    evidence: Text = ""
    how: Text = ""

    @property
    def status(self) -> NeedStatus:
        """Return the verdict.  A gap is too big only when something from outside is needed."""
        if self.fit is Fit.DOES_IT:
            return NeedStatus.COVERED
        if self.fit is Fit.NONE:
            return NeedStatus.NONE
        return NeedStatus.TOO_BIG if self.blockers else NeedStatus.PROMPT

    @property
    def blockers(self) -> list[Outside]:
        """Return what stands in the way.

        A chat reads other file types and needs nothing installed, but it cannot reach a
        service or an account.
        """
        if self.chat_with is ChatWith.NOT_POSSIBLE:
            return self.outside
        return [o for o in self.outside if o.kind in ("service", "account")]

    @property
    def reason(self) -> str:
        """Return in plain words why the gap is too big."""
        words = {
            "service": "a connection to {}",
            "account": "an account or key for {}",
            "library": "{} to be installed",
            "file_type": "support for {} files",
        }
        return "Needs " + " and ".join(words[o.kind].format(o.name) for o in self.blockers)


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

    A chat can close gaps around several tools.  A card that changes a tool is for one
    tool, so such gaps in two tools count as too big.
    """
    statuses = {v.status for v in verdicts}
    if statuses == {NeedStatus.COVERED}:
        return Overall.READY
    if statuses == {NeedStatus.NONE}:
        return Overall.NONE
    if statuses <= {NeedStatus.COVERED, NeedStatus.PROMPT}:
        if closed_in_chat(verdicts):
            return Overall.PROMPT
        changed = {v.tool for v in verdicts if v.status is NeedStatus.PROMPT}
        return Overall.PROMPT if len(changed) == 1 else Overall.TOO_BIG
    return Overall.TOO_BIG


def closed_in_chat(verdicts: list[NeedVerdict]) -> bool:
    """Return whether an AI chat can close every gap, so no tool has to be changed."""
    gaps = [v for v in verdicts if v.status is NeedStatus.PROMPT]
    return bool(gaps) and all(v.chat_with is not ChatWith.NOT_POSSIBLE for v in gaps)


def _plain(text: str) -> str:
    """Return *text* without layout, so a quote is found across line breaks and marks."""
    return " ".join(re.sub(r"[`*_#|>\"“”]|(?:^|\s)-\s", " ", text).lower().split()).strip(" .,;:")


def _problems(
    judgement: Judgement, request: str, needs: int, limits: int, tools: dict[str, ToolResources]
) -> list[str]:
    """Return what is wrong with the answer, as far as code can tell."""
    problems = []
    if sorted(v.need for v in judgement.verdicts) != list(range(1, needs + 1)):
        problems.append(f"Give exactly one verdict for each of the needs 1 to {needs}.")
    kept = {v.limit: v.kept for v in judgement.limits}
    if any(n not in kept for n in range(1, limits + 1)):
        problems.append(f"Say for each of the {limits} limits whether it is kept.")
    broken = [str(n) for n in range(1, limits + 1) if kept.get(n) is False]
    if broken and all(v.fit is Fit.DOES_IT for v in judgement.verdicts):
        problems.append(
            f"Limit {', '.join(broken)} is not kept, so the need that breaks it is not 'does_it'."
        )
    for verdict in judgement.verdicts:
        problems += _verdict_problems(verdict, request, tools)
    if any(v.status is NeedStatus.PROMPT for v in judgement.verdicts) and not judgement.gap:
        problems.append("Say in 'gap' what exactly is missing.")
    return problems


def _verdict_problems(
    verdict: NeedVerdict, request: str, tools: dict[str, ToolResources]
) -> list[str]:
    if verdict.fit is Fit.NONE:
        return []
    start = f"Need {verdict.need}:"
    # The user names the service or file type. One that only the AI thought of is a guess.
    guessed = [
        o.name
        for o in verdict.outside
        if o.kind in ("service", "file_type") and _plain(o.name) not in _plain(request)
    ]
    if verdict.fit is Fit.GAP and guessed:
        return [
            f"{start} the user never mentions {', '.join(guessed)}. Remove it from 'outside', or"
            " name it with the user's word."
        ]
    if verdict.status is NeedStatus.TOO_BIG and not verdict.tool:
        return []  # It may belong to no tool at all.
    tool = tools.get(verdict.tool)
    if tool is None:
        return [f"{start} there is no tool called '{verdict.tool}'."]
    if verdict.fit is Fit.DOES_IT:
        quote = _plain(verdict.evidence)
        if not quote or quote not in _plain(f"{tool.text}\n{tool.facts.card.model_dump_json()}"):
            return [
                f"{start} the evidence is not an exact quote from the documents of {verdict.tool}."
                " Quote them word for word, or do not say 'does_it'."
            ]
    return []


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
        problems = _problems(judgement, request, needs, limits, tools)
        if not problems:
            judgement.verdicts.sort(key=lambda v: v.need)
            return judgement
    raise BadReplyError(f"No verdict that holds up: {'; '.join(problems)}"[:500])
