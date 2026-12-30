"""The parts of the prompt card pipeline that need no database."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from src.modules.assistant.card_generator import (
    ALWAYS_FORBIDDEN,
    CardDraft,
    PromptCard,
    render_part_a,
    render_part_b,
)
from src.modules.assistant.card_resources import ResourceDoc, ToolFacts, ToolResources
from src.modules.assistant.card_verifier import code_problems
from src.modules.assistant.intent import Intent
from src.modules.assistant.needs_judge import NeedVerdict, Overall, overall
from src.modules.assistant.run_guide import template_guide
from src.modules.catalog.schemas import ToolCard

DRAFT: dict[str, Any] = {
    "context": "CSV Cleaner tidies one CSV file. clean.py is the whole tool.",
    "gap": "It cannot sort the rows.",
    "ask": "Add an option --sort-by COLUMN to clean.py that sorts the rows by that column.",
    "extra_guardrails": ["Never change the input file."],
    "files_to_read": ["clean.py", "README.md"],
    "verification": [
        "python clean.py in.csv out.csv --sort-by date writes the rows in date order.",
        "python clean.py in.csv out.csv gives the same file as before.",
        "python clean.py --help lists --sort-by.",
    ],
}


def _facts(**changes: Any) -> ToolFacts:
    values: dict[str, Any] = {
        "tool_id": uuid.uuid4(),
        "name": "CSV Cleaner",
        "maintainer_email": "maintainer@example.com",
        "repository": None,
        "folder": None,
        "card": ToolCard(
            stack="Python 3.11",
            entry_points=["python clean.py input.csv output.csv"],
            outputs="A clean copy.",
        ),
        "card_version": 1,
        "introduction": [],
    }
    return ToolFacts(**{**values, **changes})


def _resources(**changes: Any) -> ToolResources:
    docs = [
        ResourceDoc(
            chunk_id=uuid.uuid4(),
            path="README.md",
            section="Files",
            text="`clean.py` is the whole tool. See https://docs.example.com/csv",
            restricted=False,
        )
    ]
    return ToolResources(facts=_facts(**changes), docs=docs)


def _card(**changes: Any) -> PromptCard:
    return PromptCard.from_draft(CardDraft.model_validate({**DRAFT, **changes}))


# -- Intent and judge --------------------------------------------------------


@pytest.mark.parametrize(
    "reply", [{"clear": True, "goal": "x"}, {"clear": True, "needs": ["x"]}, {"clear": False}]
)
def test_an_incomplete_intent_is_refused(reply: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Intent.model_validate(reply)


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["covered:A", "covered:B"], Overall.READY),
        (["covered:A", "prompt:A"], Overall.PROMPT),
        (["prompt:A", "prompt:A"], Overall.PROMPT),
        (["prompt:A", "prompt:B"], Overall.TOO_BIG),
        (["covered:A", "too_big:A"], Overall.TOO_BIG),
        (["prompt:A", "none:"], Overall.TOO_BIG),
        (["covered:A", "none:"], Overall.TOO_BIG),
        (["none:", "none:"], Overall.NONE),
    ],
)
def test_the_verdicts_decide_the_result(statuses: list[str], expected: Overall) -> None:
    verdicts = []
    for n, item in enumerate(statuses, start=1):
        status, tool = item.split(":")
        verdict = {"need": n, "tool": tool, "fit": "gap"}
        if status in ("covered", "none"):
            verdict["fit"] = "does_it" if status == "covered" else "none"
        if status == "too_big":
            verdict["outside"] = [{"kind": "service", "name": "Slack"}]
        verdicts.append(NeedVerdict.model_validate(verdict))
    assert overall(verdicts) is expected


# -- Card --------------------------------------------------------------------


@pytest.mark.parametrize("part", ["context", "gap", "ask"])
def test_an_empty_part_is_refused(part: str) -> None:
    with pytest.raises(ValidationError):
        CardDraft.model_validate({**DRAFT, part: "  "})


def test_fewer_than_three_checks_are_refused() -> None:
    with pytest.raises(ValidationError):
        CardDraft.model_validate({**DRAFT, "verification": ["one", "two"]})


def test_fixed_rules_are_in_every_card_even_if_the_ai_gives_none() -> None:
    card = _card(extra_guardrails=[])
    assert card.guardrails == list(ALWAYS_FORBIDDEN)
    part_b = render_part_b(card, _resources())
    assert all(rule in part_b for rule in ALWAYS_FORBIDDEN)


def test_part_b_has_the_five_parts_in_order_and_ends_with_the_documents() -> None:
    part_b = render_part_b(_card(), _resources())
    titles = [line for line in part_b.splitlines() if line.startswith("## ")]
    assert titles == [
        "## 1. Context",
        "## 2. The gap",
        "## 3. What must not change",
        "## 4. The ask",
        "## 5. How to check it worked",
        "## Last step: update the documents",
    ]
    assert "Read `clean.py`, `README.md` before you change anything." in part_b
    assert "Open `README.md`" in part_b


def test_part_a_starts_with_where_the_files_are() -> None:
    github = render_part_a(_facts(repository="acme/csv"))
    assert "https://github.com/acme/csv" in github
    assert "eval/tools/csv" in render_part_a(_facts(folder="eval/tools/csv"))
    assert "Ask maintainer@example.com" in render_part_a(_facts())
    assert "Ask the 1Stop admin" in render_part_a(_facts(maintainer_email=None))


# -- Verifier, the part done by code -------------------------------------------


def test_a_good_card_has_no_problems() -> None:
    assert code_problems(_card(), _resources()) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"files_to_read": ["src/magic.py"]}, "src/magic.py"),
        ({"ask": "Add [insert option name] to clean.py."}, "placeholder"),
        ({"ask": "Get an API key from DeepL and call it from clean.py."}, "API key"),
        ({"ask": "Run pip install pandas and use it in clean.py."}, "pip install"),
        ({"context": "Read https://evil.example.net/x first."}, "https://evil.example.net/x"),
    ],
)
def test_bad_cards_are_caught(changes: dict[str, Any], expected: str) -> None:
    problems = code_problems(_card(**changes), _resources())
    assert len(problems) == 1
    assert expected in problems[0]


def test_an_address_from_the_documents_is_allowed() -> None:
    assert code_problems(_card(context="See https://docs.example.com/csv."), _resources()) == []


# -- Run guide ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("stack", "entry", "expected"),
    [
        ("Python 3.11", "python clean.py a.csv b.csv", "python clean.py a.csv b.csv"),
        ("Node.js 20", "node check.js", "node check.js"),
        ("Docker, Python", "docker run mailer", "Docker Desktop"),
        ("Claude skill", "SKILL.md", "claude.ai"),
    ],
)
def test_known_stacks_use_a_template(stack: str, entry: str, expected: str) -> None:
    card = ToolCard(stack=stack, entry_points=[entry], outputs="A clean copy.")
    guide = template_guide(_facts(card=card))
    assert guide is not None
    assert expected in guide
    assert guide.splitlines()[-1] == "**You should see:** A clean copy."


def test_unknown_stack_or_missing_command_has_no_template() -> None:
    assert template_guide(_facts(card=ToolCard(stack="Rust", entry_points=["mytool"]))) is None
    assert template_guide(_facts(card=ToolCard(stack="Python 3.11"))) is None
