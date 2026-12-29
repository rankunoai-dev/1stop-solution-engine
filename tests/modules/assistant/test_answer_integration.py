"""End-to-end checks of the chat pipeline against a real Postgres.

Only the embedding model and the LLM are faked, so the search SQL, the cache,
and the spend rows all run for real.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.llm.base import Delta, Usage
from src.modules.assistant import answer
from src.modules.platform.settings import OneStopSettings
from src.modules.retrieval.hybrid import introduction_chunks

pytestmark = pytest.mark.integration

_VECTOR = [1.0] + [0.0] * 383


class _Embedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_VECTOR for _ in texts]


class _Provider:
    """Answers with one citation; optionally fails or stops half way."""

    calls = 0
    fail = False

    async def count_tokens(self, messages: list[Any]) -> int:
        return 10

    async def stream(self, messages: list[Any], **_: Any) -> AsyncGenerator[Delta, None]:
        type(self).calls += 1
        yield Delta(text="The payroll key rotates ")
        if self.fail:
            raise RuntimeError("model went away")
        yield Delta(text="monthly [1].")

    async def get_usage(self) -> Usage:
        return Usage(input_tokens=7, output_tokens=5, cost_usd=Decimal("0.001"))


@pytest.fixture(autouse=True)
def _fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Provider, "calls", 0)
    monkeypatch.setattr(_Provider, "fail", False)
    monkeypatch.setattr(answer, "_get_embedder", lambda _s: _Embedder())
    monkeypatch.setattr(answer, "_build_provider", lambda _s: _Provider())
    monkeypatch.setattr(answer, "cost_usd", lambda *_a: Decimal("0.02"))


_URL = "https://github.com/acme/pay/blob/main/pay.md"


class _World:
    def __init__(self, conn: AsyncConnection) -> None:
        self.conn = conn
        self.space = uuid.uuid4()
        self.tool = uuid.uuid4()
        self.user = uuid.uuid4()
        self.chunk = uuid.uuid4()
        self.settings = OneStopSettings(_env_file=None)

    async def sql(self, stmt: str, **params: Any) -> list[Any]:
        result = await self.conn.execute(sa.text(stmt), params)
        return list(result.fetchall()) if result.returns_rows else []

    async def seed(self, *, restricted: bool) -> None:
        src, doc, ver = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        await self.sql(
            "INSERT INTO onestop.spaces (id, slug, name) VALUES (:i, :s, 'T')",
            i=self.space,
            s=f"t-{self.space}",
        )
        await self.sql(
            "INSERT INTO onestop.users (id, email, role) VALUES (:i, :e, 'staff')",
            i=self.user,
            e=f"{self.user}@example.test",
        )
        await self.sql(
            "INSERT INTO onestop.tools (id, space_id, slug, name) VALUES (:i, :s, :g, 'Payroll')",
            i=self.tool,
            s=self.space,
            g=f"payroll-{self.tool}",
        )
        await self.sql(
            "INSERT INTO onestop.sources (id, space_id, tool_id, kind)"
            " VALUES (:i, :s, :t, 'github_repo')",
            i=src,
            s=self.space,
            t=self.tool,
        )
        await self.sql(
            "INSERT INTO onestop.documents"
            " (id, source_id, space_id, tool_id, path, title, url, doc_type, restricted)"
            " VALUES (:i, :src, :s, :t, 'pay.md', 'Payroll key', :url, 'guide', :r)",
            i=doc,
            src=src,
            s=self.space,
            t=self.tool,
            url=_URL,
            r=restricted,
        )
        await self.sql(
            "INSERT INTO onestop.document_versions"
            " (id, document_id, revision, content_hash, raw_content, byte_size)"
            " VALUES (:i, :d, 'r1', 'h', 'x', 1)",
            i=ver,
            d=doc,
        )
        await self.sql(
            "INSERT INTO onestop.chunks (id, document_version_id, space_id, tool_id, ordinal,"
            " text, token_count, doc_type, restricted, embedding, embedding_model)"
            " VALUES (:i, :v, :s, :t, 0, 'The payroll key rotates monthly.', 6, 'guide', :r,"
            " CAST(:e AS vector), 'stub')",
            i=self.chunk,
            v=ver,
            s=self.space,
            t=self.tool,
            r=restricted,
            e=json.dumps(_VECTOR),
        )

    async def ask(
        self,
        question: str,
        *,
        is_admin: bool = False,
        tool: uuid.UUID | None = None,
        conversation: str | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        async for raw in answer.answer_stream(
            self.conn,
            question,
            uuid.UUID(conversation) if conversation else None,
            tool,
            self.user,
            self.space,
            settings=self.settings,
            is_admin=is_admin,
        ):
            events.append(json.loads(raw.removeprefix("data: ").strip()))
        return events


@pytest.fixture
async def world(db_conn: AsyncConnection) -> _World:
    return _World(db_conn)


def _of(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == kind]


async def test_search_finds_document_and_records_spend(world: _World) -> None:
    await world.seed(restricted=False)
    events = await world.ask("when does the payroll key rotate")

    assert _of(events, "citation")[0]["path"] == "pay.md"
    assert _of(events, "citation")[0]["url"] == _URL
    assert _of(events, "sources")[0]["items"][0]["url"] == _URL
    rows = await world.sql(
        "SELECT status, input_tokens, cost_usd FROM onestop.llm_calls WHERE conversation_id = :c",
        c=events[-1]["conversation_id"],
    )
    assert [(r[0], r[1], float(r[2])) for r in rows] == [("ok", 7, 0.001)]


async def test_restricted_answer_is_not_served_to_staff_from_cache(world: _World) -> None:
    await world.seed(restricted=True)
    admin = await world.ask("when does the payroll key rotate", is_admin=True)
    staff = await world.ask("when does the payroll key rotate")

    assert _of(admin, "citation")
    assert _of(staff, "abstain")
    assert not _of(staff, "token")


async def test_cached_answer_is_dropped_once_its_source_is_restricted(world: _World) -> None:
    await world.seed(restricted=False)
    await world.ask("when does the payroll key rotate")
    await world.sql("UPDATE onestop.chunks SET restricted = true WHERE id = :i", i=world.chunk)
    assert _of(await world.ask("when does the payroll key rotate"), "abstain")


async def test_cache_hit_keeps_sources_and_citations(world: _World) -> None:
    await world.seed(restricted=False)
    await world.ask("when does the payroll key rotate")
    hit = await world.ask("when does the payroll key rotate")

    assert _Provider.calls == 1
    assert hit[-1]["cache_hit"] is True
    assert _of(hit, "sources")[0]["items"][0]["tool"] == "Payroll"
    assert _of(hit, "citation")[0]["chunk_id"] == str(world.chunk)
    assert _of(hit, "citation")[0]["url"] == _URL
    cited = await world.sql(
        "SELECT chunk_id FROM onestop.citations WHERE message_id = CAST(:m AS uuid)",
        m=hit[-1]["message_id"],
    )
    assert [r[0] for r in cited] == [world.chunk]


async def test_failed_call_is_recorded(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Provider, "fail", True)
    await world.seed(restricted=False)
    events = await world.ask("when does the payroll key rotate")

    assert events[-1]["type"] == "error"
    rows = await world.sql(
        "SELECT status, cost_usd, error FROM onestop.llm_calls WHERE conversation_id = :c",
        c=events[-1]["conversation_id"],
    )
    assert [(r[0], float(r[1]), r[2]) for r in rows] == [("error", 0.0, "model went away")]


async def test_closing_the_page_keeps_the_estimated_spend(world: _World) -> None:
    await world.seed(restricted=False)
    stream = answer.answer_stream(
        world.conn,
        "when does the payroll key rotate",
        None,
        None,
        world.user,
        world.space,
        settings=world.settings,
    )
    async for raw in stream:
        if '"token"' in raw:
            break
    await stream.aclose()
    rows = await world.sql(
        "SELECT cost_usd FROM onestop.llm_calls l JOIN onestop.conversations c"
        " ON c.id = l.conversation_id WHERE c.user_id = :u",
        u=world.user,
    )
    assert [float(r[0]) for r in rows] == [0.02]


async def _add_document(world: _World, path: str, text: str, *, restricted: bool = False) -> None:
    """Add a document that the search cannot find: its vector is the opposite."""
    doc, ver = uuid.uuid4(), uuid.uuid4()
    await world.sql(
        "INSERT INTO onestop.documents"
        " (id, source_id, space_id, tool_id, path, title, doc_type, restricted)"
        " SELECT :i, id, space_id, tool_id, :p, :p, 'guide', :r"
        " FROM onestop.sources WHERE tool_id = :t",
        i=doc,
        p=path,
        r=restricted,
        t=world.tool,
    )
    await world.sql(
        "INSERT INTO onestop.document_versions"
        " (id, document_id, revision, content_hash, raw_content, byte_size)"
        " VALUES (:i, :d, 'r1', 'h', 'x', 1)",
        i=ver,
        d=doc,
    )
    await world.sql(
        "UPDATE onestop.documents SET current_version_id = :v WHERE id = :d", v=ver, d=doc
    )
    await world.sql(
        "INSERT INTO onestop.chunks (document_version_id, space_id, tool_id, ordinal,"
        " text, token_count, doc_type, restricted, embedding, embedding_model)"
        " VALUES (:v, :s, :t, 0, :x, 6, 'guide', :r, CAST(:e AS vector), 'stub')",
        v=ver,
        s=world.space,
        t=world.tool,
        x=text,
        r=restricted,
        e=json.dumps([-1.0] + [0.0] * 383),
    )


async def _introduction(world: _World, *, admin: bool = False) -> list[str]:
    chunks = await introduction_chunks(world.conn, world.tool, can_see_restricted=admin, limit=3)
    return [c.path for c in chunks]


async def test_index_document_is_used_before_the_readme(world: _World) -> None:
    await world.seed(restricted=False)
    assert await _introduction(world) == []
    await _add_document(world, "docs/README.md", "Not at the top.")
    await _add_document(world, "README.md", "About.")
    assert await _introduction(world) == ["README.md"]
    await _add_document(world, "1stop.md", "Main entry.", restricted=True)
    assert await _introduction(world) == ["README.md"]
    assert await _introduction(world, admin=True) == ["1stop.md"]


async def test_introduction_answers_when_the_search_finds_nothing(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.seed(restricted=False)
    await _add_document(world, "1stop.md", "Main entry.")
    monkeypatch.setattr(answer, "hybrid_search", AsyncMock(return_value=[]))
    events = await world.ask("wat iz dis?", tool=world.tool)
    sources = next(e for e in events if e["type"] == "sources")
    assert [i["path"] for i in sources["items"]] == ["1stop.md"]
    assert _Provider.calls == 1

    # Without a chosen tool there is no introduction to give.
    await world.ask("wat iz dis?")
    assert _Provider.calls == 1


async def test_introduction_follows_the_found_chunks(world: _World) -> None:
    await world.seed(restricted=False)
    await _add_document(world, "1stop.md", "Main entry.")
    events = await world.ask("When does the payroll key rotate?", tool=world.tool)
    sources = next(e for e in events if e["type"] == "sources")
    assert [i["path"] for i in sources["items"]] == ["pay.md", "1stop.md"]

    # Without a chosen tool, the AI still learns what each found tool is for.
    events = await world.ask("Which tool rotates the payroll key?")
    sources = next(e for e in events if e["type"] == "sources")
    assert [i["path"] for i in sources["items"]] == ["pay.md", "1stop.md"]


async def _messages(world: _World, conversation: str) -> list[tuple[str, str]]:
    rows = await world.sql(
        "SELECT role, content FROM onestop.messages"
        " WHERE conversation_id = CAST(:c AS uuid) ORDER BY created_at",
        c=conversation,
    )
    return [(r[0], r[1]) for r in rows]


async def test_question_is_saved_before_the_answer(world: _World) -> None:
    await world.seed(restricted=False)
    stream = answer.answer_stream(
        world.conn, "payroll key?", None, None, world.user, world.space, settings=world.settings
    )
    await anext(stream)
    event = json.loads((await anext(stream)).removeprefix("data: "))
    conversation = event["conversation_id"]
    assert await _messages(world, conversation) == [("user", "payroll key?")]
    assert answer.is_answering(uuid.UUID(conversation))
    async for _ in stream:
        pass
    assert [role for role, _ in await _messages(world, conversation)] == ["user", "assistant"]
    assert not answer.is_answering(uuid.UUID(conversation))


async def test_try_again_does_not_save_the_question_twice(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.seed(restricted=False)
    monkeypatch.setattr(_Provider, "fail", True)
    failed = await world.ask("payroll key?")
    conversation = failed[-1]["conversation_id"]
    assert failed[-1]["type"] == "error"
    assert not answer.is_answering(uuid.UUID(conversation))
    # Another question first: the failed one must not reach the model as history.
    await world.ask("other payroll question?", conversation=conversation)
    assert await answer._load_history(world.conn, uuid.UUID(conversation)) == []

    monkeypatch.setattr(_Provider, "fail", False)
    done = await world.ask("other payroll question?", conversation=conversation)
    assert done[-1]["type"] == "done"
    assert [m[0] for m in await _messages(world, conversation)] == ["user", "user", "assistant"]
    history = await answer._load_history(world.conn, uuid.UUID(conversation))
    assert [m.role for m in history] == ["user", "assistant"]
    assert history[0].content == "other payroll question?"


async def test_follow_up_uses_the_questions_and_sources_before_it(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.seed(restricted=False)
    first = await world.ask("when does the payroll key rotate")
    conversation = first[-1]["conversation_id"]

    asked: list[str] = []

    class _Unrelated:
        def embed(self, texts: list[str]) -> list[list[float]]:
            asked.extend(texts)
            return [[0.0, 1.0] + [0.0] * 382 for _ in texts]

    # The search itself finds nothing for these words; the cited source still comes along.
    monkeypatch.setattr(answer, "_get_embedder", lambda _s: _Unrelated())
    events = await world.ask("which is better", conversation=conversation)
    assert asked == ["when does the payroll key rotate\nwhich is better"]
    assert [i["path"] for i in _of(events, "sources")[0]["items"]] == ["pay.md"]

    await world.sql("UPDATE onestop.chunks SET restricted = true WHERE id = :i", i=world.chunk)
    assert _of(await world.ask("and now", conversation=conversation), "abstain")
