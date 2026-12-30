"""Tests for POST /api/v1/prompt-card and the upload placeholder."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from eval.seed_dummy import seed_dummy_tools
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api import routes_prompt_card
from src.modules.platform.tables import t_spaces
from tests.modules.api.test_routes_chat import _login
from tests.support.fakes import ScriptedLLM, WordEmbedder

pytestmark = pytest.mark.integration

URL = "/api/v1/prompt-card"
PROBLEM = "Remove duplicate rows from a CSV file. Trim extra spaces in every column."


@pytest.fixture
async def headers(
    client: AsyncClient, db_conn: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Log in, load the dummy tools and use the test's own connection."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    @asynccontextmanager
    async def connect() -> Any:
        async with db_conn.begin_nested():
            yield db_conn

    monkeypatch.setattr(routes_prompt_card, "transaction", connect)
    monkeypatch.setattr(routes_prompt_card, "get_embedder", lambda _m: WordEmbedder())
    unclear = {"clear": False, "question": "Which report?"}
    monkeypatch.setattr(
        routes_prompt_card, "build_provider", lambda _s: ScriptedLLM(reader=[unclear])
    )
    space = await db_conn.scalar(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    if space is None:
        space = uuid.uuid4()
        await db_conn.execute(sa.insert(t_spaces).values(id=space, slug="internal", name="I"))
    await seed_dummy_tools(db_conn, WordEmbedder(), space_id=space)
    token, csrf = await _login(client, db_conn, f"{uuid.uuid4().hex[:8]}@test.com")
    return {"X-Session-Token": token, "X-CSRF-Token": csrf}


async def test_login_is_required(client: AsyncClient) -> None:
    assert (await client.post(URL, json={"problem": PROBLEM})).status_code == 401


async def test_answer_over_the_api(client: AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post(URL, json={"problem": PROBLEM}, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert (body["outcome"], body["message"]) == ("unclear", "Which report?")


async def test_csrf_token_is_required(client: AsyncClient, headers: dict[str, str]) -> None:
    del headers["X-CSRF-Token"]
    response = await client.post(URL, json={"problem": PROBLEM}, headers=headers)
    assert response.status_code == 403


async def test_unknown_tool_gives_404(client: AsyncClient, headers: dict[str, str]) -> None:
    body = {"problem": PROBLEM, "tool_id": str(uuid.uuid4())}
    assert (await client.post(URL, json=body, headers=headers)).status_code == 404


async def test_too_many_requests_are_stopped(
    client: AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes_prompt_card, "MAX_PER_MINUTE", 1)
    first = await client.post(URL, json={"problem": PROBLEM}, headers=headers)
    second = await client.post(URL, json={"problem": PROBLEM}, headers=headers)
    assert (first.status_code, second.status_code) == (200, 429)


async def test_upload_says_that_it_is_not_built(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post("/api/v1/tools/evaluate", headers=headers)
    assert response.status_code == 501
