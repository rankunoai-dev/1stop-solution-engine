"""The messages that the prompt card pipeline shows to the user."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol

from src.modules.assistant.card_generator import PromptCard, render_part_a, render_part_b
from src.modules.assistant.card_resources import ToolFacts, ToolResources
from src.modules.assistant.quick_prompt import QuickPrompt

__all__ = [
    "card_message",
    "no_match_message",
    "not_bridgeable_message",
    "quick_message",
    "run_guide_message",
]


class _Guide(Protocol):
    @property
    def tool_name(self) -> str: ...

    @property
    def guide(self) -> str: ...


def _all_guides(guides: Sequence[_Guide]) -> str:
    if len(guides) == 1:
        return guides[0].guide
    return "\n\n".join(f"### {g.tool_name}\n\n{g.guide}" for g in guides)


def run_guide_message(guides: Sequence[_Guide]) -> str:
    """Return the message when our tools already do everything."""
    names = " and ".join(f"**{g.tool_name}**" for g in guides)
    verb = "already does this" if len(guides) == 1 else "together already do this"
    return f"{names} {verb}, without any change.\n\n{_all_guides(guides)}"


def no_match_message() -> str:
    """Return the honest answer when nothing fits."""
    return (
        "No RankUno tool solves this right now. If you think one should, try again with other"
        " words, or tell the 1Stop admin what you need."
    )


def not_bridgeable_message(facts: ToolFacts, explanation: str, guides: Sequence[_Guide]) -> str:
    """Return the message for a gap that needs a developer."""
    contact = facts.maintainer_email or "the 1Stop admin"
    message = (
        f"**{facts.name}** comes closest, but it does not do everything you need.\n\n"
        f"{explanation}\n\n"
        f"The missing part is too big a change to do yourself. Please ask {contact} about it."
    )
    if guides:
        message += f"\n\nWhat you can already use:\n\n{_all_guides(guides)}"
    return message


def quick_message(
    explanation: str, steps: Sequence[str], written: QuickPrompt, guides: Sequence[_Guide]
) -> str:
    """Return the message with one prompt for the user's own file."""
    listed = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, start=1))
    message = (
        f"{explanation}\n\nClaude can do the rest in a chat. No tool has to be changed.\n\n"
        f"{listed}\n\n```text\n{written.prompt}\n```\n\n"
        f"**You should see:** {written.you_should_see}"
    )
    if guides:
        message += f"\n\n{_all_guides(guides)}"
    return message


def card_message(card: PromptCard, resources: ToolResources, explanation: str) -> str:
    """Return the message with the steps for the person and the text for the AI."""
    part_b = render_part_b(card, resources)
    # The fence must be longer than any inside the text, or the box ends too early.
    longest = max((len(run) for run in re.findall(r"`+", part_b)), default=0)
    fence = "`" * max(3, longest + 1)
    return (
        f"**{resources.facts.name}** does most of what you need. {explanation} You can add the"
        " rest yourself with an AI assistant, without writing code.\n\n"
        f"### Part A: what you do\n\n{render_part_a(resources.facts)}\n\n"
        f"### Part B: paste this into the chat\n\n{fence}text\n{part_b}\n{fence}"
    )
