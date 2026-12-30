"""Quick prompt: the user gives a file and one prompt to Claude, and no tool is changed.

This is the normal way to close a gap.  Changing the tool (``card_generator``) is only for
what a chat cannot do, such as sending an email on another day.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import StringConstraints

from src.core.schemas import StrictModel
from src.modules.assistant.card_generator import get_the_files
from src.modules.assistant.card_resources import ToolResources
from src.modules.assistant.card_verifier import text_problems
from src.modules.assistant.structured_call import (
    BadReplyError,
    StructuredLLM,
    block,
    load_prompt,
)

__all__ = ["QuickPrompt", "is_skill", "quick_steps", "write_quick_prompt"]

_MAX_TOKENS = 900
_TRIES = 2

# Added by code, so that they are in every prompt.
_FIXED_RULES = (
    "Change nothing else in the material, and do not make anything up.",
    "If something is unclear, ask me before you start.",
    "Give me the result as a file that I can download, and say in one or two sentences what"
    " you did.",
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class QuickPrompt(StrictModel):
    """What the writer returns."""

    prompt: Text
    you_should_see: Text


def is_skill(tool: ToolResources) -> bool:
    """Return whether the tool is a Claude skill, so its files go into the chat."""
    return "skill" in tool.facts.card.stack.lower()


def _material(tool: ToolResources, run_first: list[str]) -> str:
    if run_first:
        return f"the result of {' and '.join(run_first)}"
    if is_skill(tool):
        return f"the files of {tool.facts.name} from step 1 and your own file or list"
    return "your own file"


def quick_steps(tool: ToolResources, run_first: list[str]) -> list[str]:
    """Return the steps for the person.

    Args:
        tool: The tool that the gap belongs to.
        run_first: Names of the tools whose result the chat works on.
    """
    steps = []
    if run_first:
        steps.append(f"Run {' and '.join(run_first)} as shown below and keep the result.")
    elif is_skill(tool):
        steps.append(get_the_files(tool.facts))
    return [
        *steps,
        "Open Claude in your browser (claude.ai) and start a new chat.",
        f"Click the paperclip and attach {_material(tool, run_first)}.",
        "Copy the prompt below, paste it into the chat and press Enter.",
    ]


async def write_quick_prompt(
    llm: StructuredLLM,
    request: str,
    gap: str,
    tool: ToolResources,
    *,
    run_first: list[str],
    done: list[str],
) -> QuickPrompt:
    """Return the prompt with the fixed rules added.

    Args:
        llm: The AI.
        request: The user's words and needs.
        gap: What the judge found missing.
        tool: The tool that the gap belongs to.
        run_first: Names of the tools whose result the chat works on.
        done: Needs that those tools have already met.

    Raises:
        BadReplyError: Two tries gave no usable prompt.
    """
    parts = [
        block("problem", request),
        f"Attached material, and nothing else: {_material(tool, run_first)}",
    ]
    # With only the user's own file in the chat, the tool plays no part.  The writer does not
    # get to see it, so the prompt cannot point to files that are not there.
    tool_is_used = bool(run_first) or is_skill(tool)
    if tool_is_used:
        listed = "\n".join(f"- {d}" for d in done) or "- nothing"
        parts += [
            f"Already done:\n{block('findings', listed)}",
            f"What our tools cannot do:\n{block('findings', gap)}",
            block("tool", f"{tool.facts.name}\n{tool.facts.card.model_dump_json(indent=1)}"),
            *(block("doc", f"File: {d.path}\n{d.text}") for d in tool.all_docs),
        ]
    problems: list[str] = []
    for _ in range(_TRIES):
        asked = list(parts)
        if problems:
            findings = "\n".join(f"- {p}" for p in problems)
            asked.append(f"Your last prompt was rejected. Fix this:\n{block('findings', findings)}")
        try:
            draft = await llm.ask(
                load_prompt("quick_prompt_v1.md"),
                "\n\n".join(asked),
                QuickPrompt,
                purpose="card_draft",
                max_tokens=_MAX_TOKENS,
            )
        except BadReplyError as exc:
            problems = [str(exc)]
            continue
        problems = text_problems(draft.prompt, f"{tool.text}\n{request}")
        if not problems:
            rules = "\n".join(f"- {rule}" for rule in _FIXED_RULES)
            return QuickPrompt(
                prompt=f"{draft.prompt}\n\n{rules}", you_should_see=draft.you_should_see
            )
    raise BadReplyError(f"No usable prompt: {'; '.join(problems)}"[:500])
