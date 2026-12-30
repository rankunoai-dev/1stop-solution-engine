"""Run guide for a tool that already solves the problem (R2.4, D-34).

A template per known way of running a tool.  Only when none fits is the AI asked,
once, to write the steps from the tool's documents.
"""

from __future__ import annotations

import logging
import re

from pydantic import Field

from src.core.errors import RankunoError
from src.core.schemas import StrictModel
from src.modules.assistant.card_generator import Line, get_the_files
from src.modules.assistant.card_resources import ToolFacts, ToolResources
from src.modules.assistant.structured_call import StructuredLLM, block, load_prompt

__all__ = ["RunGuideDraft", "fallback_guide", "template_guide", "write_guide"]

_logger = logging.getLogger(__name__)
_MAX_TOKENS = 1000

# The first match wins: a Docker tool written in Python is started with Docker.
_TEMPLATES = (
    (re.compile(r"\bdocker\b", re.IGNORECASE), "docker.md"),
    (re.compile(r"\bclaude\b|\bskill\b", re.IGNORECASE), "claude_code.md"),
    (re.compile(r"\bpython\b", re.IGNORECASE), "python_cli.md"),
    (re.compile(r"\bnode(?:\.?js)?\b", re.IGNORECASE), "node_cli.md"),
)


class RunGuideDraft(StrictModel):
    """What the AI returns when no template fits."""

    steps: list[Line] = Field(min_length=1, max_length=12)
    you_should_see: Line


def _ending(outputs: str) -> str:
    seen = " ".join(outputs.split()) or "the tool finishes without an error message."
    return f"**You should see:** {seen}"


def template_guide(facts: ToolFacts) -> str | None:
    """Return the guide from a template, or ``None`` when none fits."""
    card = facts.card
    name = next((file for pattern, file in _TEMPLATES if pattern.search(card.stack)), None)
    if name is None or not card.entry_points:
        return None
    steps = (
        load_prompt(f"run_guide_templates/{name}")
        .replace("{{files}}", get_the_files(facts))
        .replace("{{command}}", card.entry_points[0])
    )
    return f"{steps.strip()}\n\n{_ending(card.outputs)}"


def fallback_guide(facts: ToolFacts) -> str:
    """Return what the tool card says, for when neither a template nor the AI helps."""
    how = facts.card.how_to_run or "The documents of this tool do not say how to run it."
    contact = facts.maintainer_email or "the 1Stop admin"
    steps = f"1. {get_the_files(facts)}\n2. {how}\n3. If you get stuck, ask {contact}."
    return f"{steps}\n\n{_ending(facts.card.outputs)}"


async def write_guide(llm: StructuredLLM, resources: ToolResources) -> str | None:
    """Ask the AI once for the steps; ``None`` when that does not work out."""
    facts = resources.facts
    documents = "\n\n".join(block("doc", f"File: {d.path}\n{d.text}") for d in resources.all_docs)
    try:
        draft = await llm.ask(
            load_prompt("run_guide_v1.md"),
            f"{block('tool', f'{facts.name} {facts.card.model_dump_json(indent=1)}')}\n\n"
            f"Where the files are: {get_the_files(facts)}\n\n{documents}",
            RunGuideDraft,
            purpose="card_draft",
            max_tokens=_MAX_TOKENS,
        )
    except RankunoError:
        _logger.warning("Run guide for %s falls back to the tool card", facts.name, exc_info=True)
        return None
    steps = "\n".join(f"{n}. {step}" for n, step in enumerate(draft.steps, start=1))
    return f"{steps}\n\n{_ending(draft.you_should_see)}"
