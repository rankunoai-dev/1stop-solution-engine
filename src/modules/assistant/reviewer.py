"""The reviewer: a second AI that checks a result before the user sees it.

It did not write the result, so it does not defend it.  It gets the same texts as the agent
and reports what they do not support.  The code drops remarks about words that are nowhere in
the result or the request, because the reviewer can make things up too.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from pydantic import Field, StringConstraints

from src.core.schemas import StrictModel
from src.integrations.llm.base import Message
from src.modules.assistant.agent_plan import plain_words
from src.modules.assistant.agent_state import AgentState
from src.modules.assistant.structured_call import BadReplyError, StructuredLLM, block, load_prompt

__all__ = ["NOT_REVIEWED", "review"]

_logger = logging.getLogger(__name__)

NOT_REVIEWED = "The automatic review of this result did not work."
_MAX_TOKENS = 1200

Words = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class _Problem(StrictModel):
    quote: Words
    problem: Words


class _Review(StrictModel):
    problems: list[_Problem] = Field(default_factory=list, max_length=10)


async def review(llm: StructuredLLM, state: AgentState[Any], result: str) -> list[str]:
    """Return the mistakes in *result*; nothing if it is fine.

    Args:
        llm: The AI, with the spend caps around it.
        state: The request, everything the planner was shown and the earlier remarks.
        result: The answer or the plan.

    Raises:
        CapExceededError: A spend cap or the kill switch blocks the call.
        IntegrationError: The AI provider failed.
    """
    parts = [state.start, *state.seen]
    if remarks := state.earlier_remarks:
        parts.append(block("earlier_remarks", "\n".join(f"- {r}" for r in remarks)))
    messages = [
        Message(role="system", content=load_prompt("reviewer_v1.md")),
        Message(role="user", content="\n\n".join([*parts, block("to_check", result)])),
    ]
    try:
        found, _ = await llm.ask(messages, _Review, purpose="judge", max_tokens=_MAX_TOKENS)
    except BadReplyError as exc:
        _logger.warning("The reviewer gave no usable reply: %s", exc)
        return [NOT_REVIEWED]
    known = plain_words(f"{state.start}\n{result}")
    return [p.problem for p in found.problems if plain_words(p.quote) in known]
