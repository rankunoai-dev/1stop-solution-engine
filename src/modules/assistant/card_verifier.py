"""Card verifier: a check by code first, then one by the AI.

The code check is free and catches what can be decided for certain.  Only a card that
passes it is sent to the AI, which checks what needs understanding.
"""

from __future__ import annotations

import re

from pydantic import Field

from src.core.schemas import StrictModel
from src.modules.assistant.card_generator import PromptCard, render_part_b
from src.modules.assistant.card_resources import ToolResources
from src.modules.assistant.structured_call import StructuredLLM, block, load_prompt

__all__ = ["CardCheck", "code_problems", "text_problems", "verify_card"]

_MAX_TOKENS = 600

_PLACEHOLDER_RE = re.compile(
    r"\bTODO\b|\bTBD\b|\{\{|[\[<](?:insert|your|fill|placeholder|engine)\b[^\]>]*[\]>]",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s)>\]`\"']+")
# Things a card may never ask for: the judge would have to call the gap too complex.
_TOO_MUCH_RE = re.compile(r"\bAPI keys?\b|\b(?:pip|npm|uv|yarn) (?:install|add)\b", re.IGNORECASE)


class CardCheck(StrictModel):
    """The AI checker's answer."""

    ok: bool
    problems: list[str] = Field(default_factory=list)


def text_problems(written: str, known_text: str) -> list[str]:
    """Return placeholders in *written* and web addresses that *known_text* does not have."""
    problems = []
    if found := _PLACEHOLDER_RE.search(written):
        problems.append(f"The text still has a placeholder: {found.group()}")
    for address in dict.fromkeys(u.rstrip(".,;:") for u in _URL_RE.findall(written)):
        if address not in known_text:
            problems.append(f"This address is not in the tool's documents: {address}")
    return problems


def code_problems(card: PromptCard, resources: ToolResources) -> list[str]:
    """Return what is wrong with the card, as far as code can tell."""
    written = "\n".join([card.context, card.gap, card.ask, *card.guardrails, *card.verification])
    problems = text_problems(written, resources.text)
    if found := _TOO_MUCH_RE.search(card.ask):
        problems.append(f"The ask goes beyond a small change: {found.group()}")
    known = resources.known_files
    problems += [
        f"The tool's documents do not mention this file: {file}"
        for file in card.files_to_read
        if file.strip("`").removeprefix("./") not in known
    ]
    return problems


async def verify_card(
    llm: StructuredLLM, problem: str, card: PromptCard, resources: ToolResources
) -> list[str]:
    """Return the problems of the card; an empty list means that it may be shown."""
    if problems := code_problems(card, resources):
        return problems
    documents = "\n\n".join(block("doc", f"File: {d.path}\n{d.text}") for d in resources.all_docs)
    check = await llm.ask(
        load_prompt("card_checker_v1.md"),
        "\n\n".join(
            [block("problem", problem), documents, block("card", render_part_b(card, resources))]
        ),
        CardCheck,
        purpose="judge",
        max_tokens=_MAX_TOKENS,
    )
    if check.ok and not check.problems:
        return []
    return check.problems or ["The checker rejected the card without a reason."]
