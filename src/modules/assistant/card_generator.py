"""Prompt card: the AI writes the parts, the code builds the card (R2.3, D-32).

The AI fills in only what is special about this tool and this gap.  The fixed rules,
the order of work, the steps for the person and the "update the documents" step come
from the code, so they can never be missing or softened.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, StringConstraints

from src.core.schemas import StrictModel
from src.modules.assistant.card_resources import ToolFacts, ToolResources
from src.modules.assistant.structured_call import StructuredLLM, block, load_prompt

__all__ = [
    "ALWAYS_FORBIDDEN",
    "CardDraft",
    "PromptCard",
    "get_the_files",
    "part_a_steps",
    "render_part_a",
    "render_part_b",
    "write_card",
]

_MAX_TOKENS = 2000

ALWAYS_FORBIDDEN = (
    "Do not change any existing login or authentication.",
    "Do not add calls to an outside service or API that the tool does not already use.",
    "Do not rename or remove any existing command, option or setting.",
    "Do not delete or weaken any existing test.",
    "Do not add dependencies that need a paid licence.",
)

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]


class CardDraft(StrictModel):
    """What the card writer returns."""

    context: Line
    gap: Line
    ask: Line
    extra_guardrails: list[Line] = Field(default_factory=list, max_length=6)
    files_to_read: list[Line] = Field(min_length=1, max_length=6)
    verification: list[Line] = Field(min_length=3, max_length=5)


class PromptCard(StrictModel):
    """The five parts of a card."""

    context: Line
    gap: Line
    guardrails: list[Line] = Field(min_length=len(ALWAYS_FORBIDDEN))
    ask: Line
    files_to_read: list[Line] = Field(min_length=1)
    verification: list[Line] = Field(min_length=3, max_length=5)

    @classmethod
    def from_draft(cls, draft: CardDraft) -> Self:
        """Add the fixed rules to the AI's draft."""
        return cls(
            context=draft.context,
            gap=draft.gap,
            guardrails=[*ALWAYS_FORBIDDEN, *draft.extra_guardrails],
            ask=draft.ask,
            files_to_read=draft.files_to_read,
            verification=draft.verification,
        )


async def write_card(
    llm: StructuredLLM,
    problem: str,
    gap: str,
    resources: ToolResources,
    *,
    findings: list[str],
) -> PromptCard:
    """Ask the writer once; *findings* says what was wrong with the try before."""
    documents = "\n\n".join(
        block("doc", f"File: {d.path}\nSection: {d.section}\n{d.text}") for d in resources.all_docs
    )
    facts = resources.facts
    parts = [
        block("problem", problem),
        f"The gap that the judge found:\n{block('findings', gap)}",
        block("tool", f"{facts.name}\n{facts.card.model_dump_json(indent=1)}"),
        documents,
    ]
    if findings:
        listed = "\n".join(f"- {f}" for f in findings)
        parts.append(f"Your last card was rejected. Fix this:\n{block('findings', listed)}")
    draft = await llm.ask(
        load_prompt("card_draft_v1.md"),
        "\n\n".join(parts),
        CardDraft,
        purpose="card_draft",
        max_tokens=_MAX_TOKENS,
    )
    return PromptCard.from_draft(draft)


def get_the_files(facts: ToolFacts) -> str:
    """Return the sentence that says where the tool's files are."""
    if facts.repository:
        return (
            f"Go to https://github.com/{facts.repository}, click the green **Code** button and"
            " choose **Download ZIP**."
        )
    if facts.folder:
        return f"Open the folder `{facts.folder}` and copy its files to your computer."
    return f"Ask {facts.maintainer_email or 'the 1Stop admin'} for the files of {facts.name}."


def part_a_steps(facts: ToolFacts) -> list[str]:
    """Return the steps for the person, who needs no coding knowledge."""
    receiver = facts.maintainer_email or "the 1Stop admin"
    return [
        get_the_files(facts),
        "Open Claude in your browser (claude.ai) and start a new chat.",
        "Click the paperclip and attach the files from step 1.",
        "Copy the whole box called **Part B** below and paste it into the chat. Change nothing.",
        "Press Enter and wait. This usually takes a few minutes.",
        "Download the changed files that Claude gives you.",
        f"Send the changed files to {receiver}, who checks them before others use them.",
    ]


def render_part_a(facts: ToolFacts) -> str:
    """Return the steps for the person as a numbered list."""
    return "\n".join(f"{n}. {step}" for n, step in enumerate(part_a_steps(facts), start=1))


def render_part_b(card: PromptCard, resources: ToolResources) -> str:
    """Return the text for the AI that changes the tool."""
    paths = {d.path for d in resources.all_docs}
    main_document = next(
        (p for p in ("README.md", "1stop.md", "SKILL.md") if p in paths), "README.md"
    )
    files = ", ".join(f"`{f}`" for f in card.files_to_read)

    def bullets(items: list[str]) -> str:
        return "\n".join(f"- {item}" for item in items)

    return "\n\n".join(
        [
            f"You are changing an existing tool called {resources.facts.name}. Its files are"
            " attached. Follow this card exactly.",
            f"## 1. Context\n{card.context}",
            f"## 2. The gap\n{card.gap}",
            f"## 3. What must not change\n{bullets(card.guardrails)}",
            f"## 4. The ask\n{card.ask}\n\nWork in this order:\n"
            f"1. Read {files} before you change anything.\n"
            "2. Write the change in one sentence. "
            "If it breaks a rule of part 3, stop and say so.\n"
            "3. After every file you change, check it against part 3. Undo what breaks a rule.\n"
            "4. Go through part 5 one by one. Fix what fails before you say you are done.",
            f"## 5. How to check it worked\n{bullets(card.verification)}",
            "## Last step: update the documents\n"
            f"Open `{main_document}` and describe in one paragraph what the tool can do now. If"
            " the file does not exist, create it. Then give back all the files of the tool.",
        ]
    )
