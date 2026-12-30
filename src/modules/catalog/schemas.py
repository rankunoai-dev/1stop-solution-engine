"""Pydantic models for the tool-card catalog (R1.11)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from src.core.schemas import StrictModel

__all__ = [
    "CardFieldEvidence",
    "CardState",
    "HANDOVER_QUESTIONS",
    "ToolCard",
]


class CardState(StrEnum):
    """State machine values stored in ``onestop.tool_cards.state``."""

    DRAFT = "draft"
    IN_REVIEW = "in_review"
    PUBLISHED = "published"


class ToolCard(StrictModel):
    """Structured facts about a tool, edited by admins and approved for indexing."""

    problem: str = Field(default="", description="What problem this tool solves.")
    inputs: str = Field(default="", description="What inputs it accepts.")
    outputs: str = Field(default="", description="What it produces.")
    link: str = Field(
        default="",
        pattern=r"^(https://\S+)?$",
        description="Address where users open the tool. It must start with https://.",
    )
    how_to_run: str = Field(default="", description="Step-by-step guide to running it.")
    stack: str = Field(default="", description="Technology stack (e.g. Python 3.11).")
    entry_points: list[str] = Field(
        default_factory=list, description="Main entry-point files or commands."
    )
    capabilities: list[str] = Field(
        default_factory=list, description="Key capabilities as a bullet list."
    )
    guardrails: list[str] = Field(
        default_factory=list, description="Things this tool must never do."
    )
    limitations: list[str] = Field(default_factory=list, description="Known limitations.")


class CardFieldEvidence(StrictModel):
    """Source citations per ToolCard field — shown to the admin reviewer."""

    problem: str = Field(default="")
    inputs: str = Field(default="")
    outputs: str = Field(default="")
    how_to_run: str = Field(default="")
    stack: str = Field(default="")
    entry_points: str = Field(default="")
    capabilities: str = Field(default="")
    guardrails: str = Field(default="")
    limitations: str = Field(default="")


# Eight questions the tool author answers during onboarding (D-29).
HANDOVER_QUESTIONS: dict[str, str] = {
    "common_questions": "What questions do users ask most often about this tool?",
    "common_errors": "What errors do users encounter most, and what fixes them?",
    "limitations": "What can this tool NOT do? When should users choose a different tool?",
    "gotchas": "What surprises or non-obvious behaviours should a new user know about?",
    "related_tools": "Which other in-house tools does this one complement or depend on?",
    "example_inputs": "Give 2–3 real example inputs that this tool handles well.",
    "example_outputs": "What is the expected output for those examples?",
    "documentation_quality": (
        "How complete and up to date is the existing documentation? What gaps remain?"
    ),
}
