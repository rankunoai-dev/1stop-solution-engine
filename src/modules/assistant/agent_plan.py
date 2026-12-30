"""The plan that the agent gives to the user, and the checks that code can do on it.

A plan is a short list of steps.  Each step is a tool, a prompt for a Claude chat or
something done by hand.  What nobody can do yet is listed as open.  The agent decides what
goes into the plan; this module only refuses what is wrong for certain.
"""

from __future__ import annotations

import re
import uuid
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from src.core.schemas import StrictModel
from src.modules.assistant.tool_facts import ToolFacts

__all__ = [
    "KnownTool",
    "OpenPart",
    "Plan",
    "PlanStep",
    "PlanView",
    "StepKind",
    "plain_words",
    "plan_problems",
    "plan_text",
    "plan_view",
]

Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=800)]
Needed = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]

# Added by code, so that they are in every prompt.
FIXED_RULES = (
    "Change nothing else in the material, and do not make anything up.",
    "If something is unclear, ask me before you start.",
    "Give me the result as a file that I can download, and say in one or two sentences what"
    " you did.",
)

_PLACEHOLDER_RE = re.compile(
    r"\bTODO\b|\bTBD\b|\{\{|[\[<](?:insert|paste|add|enter|your|fill|placeholder)\b[^\]>]*[\]>]",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s)>\]`\"']+")
# The tools are deployed, so a user never needs a terminal.
_COMMAND_RE = re.compile(
    r"\b(?:pip|npm|uv|yarn) (?:install|add)\b|\bgit clone\b|\bdocker (?:run|compose|build)\b"
    r"|\b(?:python3?|node|bash) \S+\.\w+|\bterminal\b|\bcommand line\b",
    re.IGNORECASE,
)

# Settings files belong to the maintainer.  Data files such as .json or .csv are fine.
_SETTINGS_RE = re.compile(
    r"[\w./-]*\.(?:ya?ml|toml|ini|cfg|conf|env)\b|\bconfig\.\w+|\b(?:config|configuration|settings)"
    r" files?\b|\bsource code\b",
    re.IGNORECASE,
)


class StepKind(StrEnum):
    """Who or what does a step."""

    TOOL = "tool"
    PROMPT = "prompt"
    BY_HAND = "by_hand"


class PlanStep(StrictModel):
    """One step as the agent writes it."""

    kind: StepKind
    title: Needed
    tool: Text = ""
    do: Text = ""
    evidence: Text = ""
    attach: Text = ""
    prompt: Long = ""
    result: Text = ""


class OpenPart(StrictModel):
    """A need that no step covers."""

    need: Needed
    why: Needed
    tool: Text = ""
    request: Long = ""


class LeftOut(StrictModel):
    """A tool that the agent has read but does not use."""

    tool: Needed
    why: Needed


class Plan(StrictModel):
    """The whole plan as the agent writes it."""

    goal: Needed
    steps: list[PlanStep] = Field(default_factory=list, max_length=8)
    open: list[OpenPart] = Field(default_factory=list, max_length=8)
    left_out: list[LeftOut] = Field(default_factory=list, max_length=8)


class StepView(PlanStep):
    """A step with what the code knows about its tool."""

    tool_id: uuid.UUID | None = None
    link: str | None = None
    contact: str | None = None
    prompt: str = ""


class OpenView(OpenPart):
    """An open part with the person to ask."""

    contact: str | None = None


class PlanView(StrictModel):
    """The plan as the user sees it.  It is saved with the message."""

    goal: str
    steps: list[StepView]
    open: list[OpenView]
    uses_tools: bool
    doubts: list[str] = Field(default_factory=list)
    """What the reviewer still finds wrong."""


class KnownTool:
    """A tool that the agent has read, with all of its text that the agent has seen."""

    def __init__(self, facts: ToolFacts) -> None:
        """Start with the card and the introduction."""
        self.facts = facts
        self._texts = [facts.card.model_dump_json(), *_card_lines(facts)]
        self._texts += [d.text for d in facts.introduction]

    def add(self, text: str) -> None:
        """Remember a section that a search has shown."""
        self._texts.append(text)

    @property
    def text(self) -> str:
        """Return everything the agent has seen of this tool."""
        return "\n".join(self._texts)

    @property
    def is_skill(self) -> bool:
        """Return whether the tool is a Claude skill, which is used inside a chat."""
        return "skill" in self.facts.card.stack.lower()


def _card_lines(facts: ToolFacts) -> list[str]:
    card = facts.card
    return [card.problem, card.inputs, card.outputs, card.how_to_run, *card.capabilities]


def plain_words(text: str) -> str:
    """Return *text* without layout, so a quote is found across line breaks and marks."""
    return " ".join(re.sub(r"[`*_#|>\"“”]|(?:^|\s)-\s", " ", text).lower().split()).strip(" .,;:")


def plan_problems(plan: Plan, request: str, tools: dict[str, KnownTool]) -> list[str]:
    """Return what is wrong with *plan*, in words that the agent can act on.

    Args:
        plan: The agent's plan.
        request: Everything the user wrote in this chat.
        tools: The tools that the agent has read, by lower-case name.
    """
    if not plan.steps and not plan.open:
        return ["The plan is empty. Give steps, or say in 'open' what cannot be done."]
    known = "\n".join([request, *(t.text for t in tools.values())])
    problems = []
    for number, step in enumerate(plan.steps, start=1):
        problems += [f"Step {number}: {p}" for p in _step_problems(step, known, tools)]
        found = _SETTINGS_RE.search(f"{step.do}\n{step.attach}")
        if found and found.group().lower() not in request.lower():
            problems.append(
                f"Step {number}: users never change a tool's files ('{found.group()}'). If the user"
                " wants something that is set there, put it in 'open' with a request to the"
                " maintainer. Otherwise just take it out."
            )
    used = {name.lower() for name in [s.tool for s in plan.steps] + [p.tool for p in plan.open]}
    explained = {left.tool.lower() for left in plan.left_out}
    problems += [
        f"You read {tool.facts.name} but do not use it. Use it, or say why not in 'left_out'."
        for name, tool in tools.items()
        if name not in used | explained
    ]
    for part in plan.open:
        if part.tool and part.tool.lower() not in tools:
            problems.append(f"Open part '{part.need}': read the tool '{part.tool}' first.")
        if part.tool and not part.request:
            problems.append(f"Open part '{part.need}': write the request to the maintainer.")
        problems += _text_problems(part.request, known)
    return problems


def _step_problems(step: PlanStep, known: str, tools: dict[str, KnownTool]) -> list[str]:
    problems = _text_problems(f"{step.do}\n{step.attach}\n{step.prompt}", known)
    if found := _COMMAND_RE.search(f"{step.do}\n{step.attach}"):
        problems.append(
            f"keep this step, but take out the command ('{found.group()}'). The tool is already"
            " running at its link. Say only what the user enters there, such as an address or a"
            " file, and which option to pick."
        )
    if step.kind is StepKind.PROMPT and not (step.prompt and step.attach):
        problems.append("a prompt step needs 'prompt' and 'attach'.")
    if step.kind is not StepKind.PROMPT and not step.do:
        problems.append("say in 'do' what the user does.")
    if step.kind is StepKind.TOOL and not step.tool:
        problems.append("name the tool.")
    if step.kind is StepKind.BY_HAND and step.tool:
        problems.append("a step by hand names no tool. Use the kind 'tool' to use one.")
    if step.tool and step.kind is not StepKind.BY_HAND:
        problems += _tool_problems(step, tools.get(step.tool.lower()))
    return problems


def _tool_problems(step: PlanStep, tool: KnownTool | None) -> list[str]:
    if tool is None:
        return [f"you have not read a tool called '{step.tool}'. Read it first."]
    if tool.is_skill and step.kind is StepKind.TOOL:
        return [f"{step.tool} is a Claude skill, so it belongs in a 'prompt' step."]
    if not tool.is_skill and step.kind is StepKind.PROMPT:
        return [
            f"{step.tool} is not a Claude skill. Leave 'tool' empty here, and give the tool its"
            " own step if it is needed."
        ]
    quote = plain_words(step.evidence)
    examples = "; ".join(tool.facts.card.capabilities[:4])
    if not quote or quote not in plain_words(tool.text):
        return [
            f"the evidence '{step.evidence[:120]}' is not an exact quote from the text of"
            f" {step.tool}. Copy one short piece word for word, without joining several"
            f" (its card says: {examples or 'nothing about this'}). Leave the tool out only if"
            " no text shows that it does this."
        ]
    return []


def _text_problems(written: str, known: str) -> list[str]:
    """Return placeholders in *written* and web addresses that nobody has mentioned."""
    problems = []
    if found := _PLACEHOLDER_RE.search(written):
        problems.append(f"the text still has a placeholder: {found.group()}")
    for address in dict.fromkeys(u.rstrip(".,;:") for u in _URL_RE.findall(written)):
        if address not in known:
            problems.append(f"nobody mentioned this address: {address}")
    return problems


def plan_view(plan: Plan, tools: dict[str, KnownTool], doubts: list[str] | None = None) -> PlanView:
    """Add links, contacts and the fixed prompt rules to a plan that has been checked."""
    steps = []
    for step in plan.steps:
        facts = tools[step.tool.lower()].facts if step.tool else None
        view = StepView(**step.model_dump())
        if step.kind is StepKind.PROMPT:
            rules = "\n".join(f"- {rule}" for rule in FIXED_RULES)
            view.prompt = f"{step.prompt}\n\n{rules}"
        if facts is not None:
            view.tool, view.tool_id = facts.name, facts.tool_id
            view.link, view.contact = facts.card.link or None, facts.maintainer_email
        steps.append(view)
    parts = []
    for part in plan.open:
        contact = tools[part.tool.lower()].facts.maintainer_email if part.tool else None
        parts.append(OpenView(**part.model_dump(), contact=contact))
    return PlanView(
        goal=plan.goal,
        steps=steps,
        open=parts,
        uses_tools=any(s.tool for s in steps),
        doubts=doubts or [],
    )


def plan_text(plan: PlanView) -> str:
    """Return the plan as plain text: for the next question of the chat, and for old readers."""
    lines = [plan.goal]
    for number, step in enumerate(plan.steps, start=1):
        what = {StepKind.TOOL: step.tool, StepKind.PROMPT: "Claude prompt"}.get(
            step.kind, "By hand"
        )
        lines.append(f"{number}. {step.title} ({what})")
        lines += [f"   {t}" for t in (step.do, step.attach and f"Attach: {step.attach}") if t]
        if step.prompt:
            lines.append(f"   Prompt: {step.prompt}")
    lines += [f"Still open: {part.need}. {part.why}" for part in plan.open]
    lines += [f"Please check: {doubt}" for doubt in plan.doubts]
    return "\n".join(lines)
