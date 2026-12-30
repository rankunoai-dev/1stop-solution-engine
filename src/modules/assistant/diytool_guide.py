"""The messages that the prompt card pipeline shows to the user."""

from __future__ import annotations

import re

from src.modules.assistant.card_generator import PromptCard, render_part_a, render_part_b
from src.modules.assistant.card_resources import ToolFacts, ToolResources

__all__ = ["card_message", "no_match_message", "not_bridgeable_message", "run_guide_message"]


def run_guide_message(facts: ToolFacts, guide: str) -> str:
    """Return the message for a tool that already does the job."""
    return f"**{facts.name}** already does this. You can use it as it is.\n\n{guide}"


def no_match_message() -> str:
    """Return the honest answer when nothing fits."""
    return (
        "No RankUno tool solves this right now. If you think one should, try again with other"
        " words, or tell the 1Stop admin what you need."
    )


def not_bridgeable_message(facts: ToolFacts, explanation: str) -> str:
    """Return the message for a gap that needs a developer."""
    contact = facts.maintainer_email or "the 1Stop admin"
    return (
        f"**{facts.name}** comes closest, but it does not do everything you need.\n\n"
        f"{explanation}\n\n"
        f"This is too big a change to do yourself. Please ask {contact} about it."
    )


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
