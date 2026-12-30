"""What the code refuses in a plan, and what it adds to one."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from src.modules.assistant.agent_plan import (
    FIXED_RULES,
    KnownTool,
    Plan,
    plan_problems,
    plan_text,
    plan_view,
)
from src.modules.assistant.tool_facts import ToolFacts
from src.modules.catalog.schemas import ToolCard

LINK = "https://example.com/tools/csv-cleaner"
REQUEST = "Remove duplicates from my CSV and sort it by date"


def _tool(name: str, **card: Any) -> KnownTool:
    facts = ToolFacts(uuid.uuid4(), name, "owner@example.com", ToolCard(**card), [])
    return KnownTool(facts)


TOOLS = {
    "csv cleaner": _tool("CSV Cleaner", link=LINK, capabilities=["Remove duplicate rows"]),
    "meta writer": _tool("Meta Writer", stack="Claude skill", problem="Writes page titles."),
}
CLEAN = {
    "kind": "tool",
    "title": "Remove the duplicates",
    "tool": "CSV Cleaner",
    "do": "Upload your CSV file and start.",
    "evidence": "Remove duplicate rows",
}
SORT = {
    "kind": "prompt",
    "title": "Sort by date",
    "attach": "the clean CSV file from step 1",
    "prompt": "Sort the rows of the attached CSV file by date.",
}
SKILL = {**SORT, "tool": "Meta Writer", "evidence": "Writes page titles"}
SLACK = {"kind": "by_hand", "title": "Post it", "do": "Post the file in your Slack channel."}
OPEN = {"need": "Send on Friday", "why": "The day is fixed.", "tool": "", "request": ""}


def _plan(*steps: dict[str, Any], open_: list[dict[str, Any]] | None = None) -> Plan:
    used = {s.get("tool", "") for s in steps} | {p["tool"] for p in open_ or []}
    names = {"CSV Cleaner", "Meta Writer"}
    return Plan.model_validate(
        {
            "goal": "A clean file",
            "steps": steps,
            "open": open_ or [],
            "left_out": [{"tool": n, "why": "Not needed."} for n in names - used],
        }
    )


@pytest.mark.parametrize(
    "plan",
    [
        _plan(CLEAN),
        _plan(CLEAN, SORT),
        _plan(SORT, CLEAN),
        _plan(CLEAN, SORT, CLEAN),
        _plan(SKILL),
        _plan(SORT),
        _plan(CLEAN, SLACK),
        _plan(SLACK),
        _plan(open_=[OPEN]),
        _plan(CLEAN, open_=[{**OPEN, "tool": "CSV Cleaner", "request": "Please add a day."}]),
    ],
)
def test_every_shape_of_a_plan_is_allowed(plan: Plan) -> None:
    assert plan_problems(plan, REQUEST, TOOLS) == []


@pytest.mark.parametrize(
    ("plan", "problem"),
    [
        (_plan(), "empty"),
        (_plan({**CLEAN, "tool": "Magic Tool"}), "have not read"),
        (_plan({**CLEAN, "tool": ""}), "name the tool"),
        (_plan({**CLEAN, "evidence": "It sorts rows by any column"}), "not an exact quote"),
        (_plan({**CLEAN, "evidence": ""}), "its card says: Remove duplicate rows"),
        (_plan({**CLEAN, "do": ""}), "what the user does"),
        (_plan({**CLEAN, "do": "Run python clean.py in.csv out.csv"}), "take out the command"),
        (_plan({**CLEAN, "do": "Use pip install first"}), "take out the command"),
        (_plan({**CLEAN, "tool": "Meta Writer"}), "is a Claude skill"),
        (_plan({**SORT, "tool": "CSV Cleaner"}), "not a Claude skill"),
        (_plan({**SORT, "attach": ""}), "needs 'prompt' and 'attach'"),
        (_plan({**SORT, "prompt": "Sort by [your column]"}), "placeholder"),
        (_plan({**SORT, "prompt": "The pages: [Paste your list here]"}), "placeholder"),
        (_plan({**SORT, "prompt": "Use https://evil.example/x"}), "nobody mentioned"),
        (_plan({**SLACK, "tool": "CSV Cleaner"}), "names no tool"),
        (_plan({**CLEAN, "do": "Set the day in config.yaml."}), "never change a tool's files"),
        (_plan(CLEAN, {**SLACK, "do": "Edit the settings file."}), "never change a tool's files"),
        (Plan.model_validate({"goal": "x", "steps": [CLEAN]}), "You read Meta Writer but"),
        (_plan(open_=[{**OPEN, "tool": "Magic Tool", "request": "x"}]), "read the tool"),
        (_plan(open_=[{**OPEN, "tool": "CSV Cleaner"}]), "write the request"),
    ],
)
def test_what_is_wrong_for_certain_is_refused(plan: Plan, problem: str) -> None:
    assert problem in "\n".join(plan_problems(plan, REQUEST, TOOLS))


def test_code_adds_the_link_the_contact_and_the_fixed_rules() -> None:
    part = {**OPEN, "tool": "csv cleaner", "request": "Please add a day."}
    view = plan_view(_plan({**CLEAN, "tool": "csv cleaner"}, SORT, open_=[part]), TOOLS)
    tool, prompt = view.steps
    assert (tool.tool, tool.link, tool.contact) == ("CSV Cleaner", LINK, "owner@example.com")
    assert all(rule in prompt.prompt for rule in FIXED_RULES)
    assert view.open[0].contact == "owner@example.com"
    assert view.uses_tools
    assert not plan_view(_plan(SORT), TOOLS).uses_tools


def test_a_settings_file_of_the_user_is_allowed() -> None:
    plan = _plan(CLEAN, {**SORT, "attach": "your config.yaml"})
    assert plan_problems(plan, "Explain my config.yaml", TOOLS) == []


def test_the_user_sees_what_the_reviewer_doubts() -> None:
    view = plan_view(_plan(CLEAN), TOOLS, ["The limit is 5 MB."])
    assert view.doubts == ["The limit is 5 MB."]
    assert "Please check: The limit is 5 MB." in plan_text(view)


def test_the_text_of_a_plan_names_every_step() -> None:
    text = plan_text(plan_view(_plan(CLEAN, SORT, SLACK, open_=[OPEN]), TOOLS))
    assert "1. Remove the duplicates (CSV Cleaner)" in text
    assert "2. Sort by date (Claude prompt)" in text
    assert "3. Post it (By hand)" in text
    assert "Still open: Send on Friday" in text
