"""The match score of the sample problems, against a real Postgres."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from eval.seed_dummy import seed_dummy_tools
from src.modules.platform.tables import t_chunks, t_settings_kv
from src.modules.retrieval.confidence import (
    MatchThresholds,
    find_best_tool,
    load_thresholds,
    score_to_state,
)
from tests.support.fakes import WordEmbedder

pytestmark = pytest.mark.integration

_PROBLEMS = [
    json.loads(line)
    for line in Path("eval/sets/prompt_card.jsonl").read_text(encoding="utf-8").splitlines()
]


@pytest.mark.parametrize("sample", _PROBLEMS, ids=lambda s: s["id"])
async def test_sample_problems(db_conn: AsyncConnection, sample: dict[str, str]) -> None:
    space, tools = await seed_dummy_tools(db_conn, WordEmbedder())
    match = await find_best_tool(db_conn, WordEmbedder(), space, sample["problem"])
    score = match.score(MatchThresholds()) if match else 0.0
    assert score_to_state(score, MatchThresholds()) == sample["state"], match
    if sample["tool"]:
        assert match is not None
        assert match.tool_id == tools[sample["tool"]]


async def test_a_limitation_is_not_a_capability(db_conn: AsyncConnection) -> None:
    """The documents say "it does not repair links": that must not count as a match."""
    space, tools = await seed_dummy_tools(db_conn, WordEmbedder())
    match = await find_best_tool(
        db_conn, WordEmbedder(), space, "Repair broken links", tool_id=tools["link-checker"]
    )
    assert match is not None
    assert match.missing_words == ["repair"]


async def test_only_the_chosen_tool_is_scored(db_conn: AsyncConnection) -> None:
    space, tools = await seed_dummy_tools(db_conn, WordEmbedder())
    match = await find_best_tool(
        db_conn,
        WordEmbedder(),
        space,
        "Remove duplicate rows from a CSV file",
        tool_id=tools["report-mailer"],
    )
    assert match is None or match.tool_id == tools["report-mailer"]


async def test_restricted_documents_do_not_count_for_staff(db_conn: AsyncConnection) -> None:
    space, tools = await seed_dummy_tools(db_conn, WordEmbedder())
    await db_conn.execute(
        sa.update(t_chunks)
        .where(t_chunks.c.tool_id == tools["csv-cleaner"])
        .values(restricted=True)
    )
    problem = "Remove duplicate rows from a CSV file"
    staff = await find_best_tool(db_conn, WordEmbedder(), space, problem)
    admin = await find_best_tool(
        db_conn, WordEmbedder(), space, problem, can_see_restricted=True
    )
    assert staff is None or staff.tool_id != tools["csv-cleaner"]
    assert admin is not None
    assert admin.tool_id == tools["csv-cleaner"]


async def test_thresholds_come_from_the_settings(db_conn: AsyncConnection) -> None:
    assert await load_thresholds(db_conn) == MatchThresholds(full=0.8, partial=0.4)
    row = {"key": "match_thresholds", "value": {"full": 0.9, "partial": 0.5}}
    await db_conn.execute(sa.insert(t_settings_kv).values(**row))
    assert await load_thresholds(db_conn) == MatchThresholds(full=0.9, partial=0.5)


async def test_seeding_twice_changes_nothing(db_conn: AsyncConnection) -> None:
    space, tools = await seed_dummy_tools(db_conn, WordEmbedder())
    assert await seed_dummy_tools(db_conn, WordEmbedder(), space_id=space) == (space, tools)
