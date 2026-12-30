"""A chat must not hold a pooled database connection while the model writes."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.integrations.llm.base import Delta, Usage
from src.modules.api.app import create_app
from src.modules.api.deps import streaming_user
from src.modules.platform.auth import UserRow
from src.modules.platform.db import get_engine, reset_engine
from src.modules.platform.settings import reset_onestop_settings
from src.modules.retrieval.ranking import ScoredChunk

_ANSWER = "src.modules.assistant.answer"
_AGENT = "src.modules.assistant.agent_chat"
_HELLO = '{"action": "answer", "text": "Hello!", "basis": "general"}'


@pytest.mark.integration
@pytest.mark.parametrize(
    ("mode", "module", "reply"),
    [("workflow", _ANSWER, "Use Docker [1]."), ("agent", _AGENT, _HELLO)],
)
async def test_no_connection_is_held_while_the_model_writes(
    apply_migrations: None,
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    module: str,
    reply: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    monkeypatch.setenv("CHAT_MODE", mode)
    reset_onestop_settings()
    reset_engine()
    app = create_app()
    app.dependency_overrides[streaming_user] = lambda: UserRow(
        id=uuid.uuid4(), email="a@b.test", display_name=None, role="staff", is_active=True
    )
    chunk = ScoredChunk(
        chunk_id=uuid.uuid4(),
        score=0.5,
        tool_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        ordinal=1,
        heading_path=["Deploy"],
        text="Use Docker.",
        token_count=3,
        doc_type="guide",
        doc_date=date(2024, 1, 1),
        authoritative=True,
        restricted=False,
        path="README.md",
        title="Guide",
        adr_status=None,
    )
    held: list[int] = []

    async def _stream(*_args: object, **_kwargs: object) -> AsyncGenerator[Delta, None]:
        held.append(get_engine().pool.checkedout())  # type: ignore[attr-defined]
        yield Delta(text=reply)

    usage = Usage(input_tokens=1, output_tokens=1, cost_usd=Decimal("0"))
    provider = MagicMock(
        stream=_stream,
        count_tokens=AsyncMock(return_value=10),
        get_usage=AsyncMock(return_value=usage),
        aclose=AsyncMock(),
    )
    guard = MagicMock(reserve=AsyncMock(), record=AsyncMock(), settle=AsyncMock())
    embedder = MagicMock()
    embedder.embed.return_value = [[0.1] * 384]
    with (
        patch("src.modules.api.routes_chat.check_and_increment", AsyncMock(return_value=True)),
        patch(f"{module}._get_internal_space_id", AsyncMock(return_value=uuid.uuid4())),
        patch(f"{module}._get_or_create_conversation", AsyncMock(return_value=uuid.uuid4())),
        patch(f"{_ANSWER}.cache_lookup", AsyncMock(return_value=None)),
        patch(f"{_ANSWER}.cache_write", AsyncMock()),
        patch(f"{module}._save_question", AsyncMock()),
        patch(f"{module}._save_answer", AsyncMock(return_value=uuid.uuid4())),
        patch(f"{_ANSWER}._get_embedder", return_value=embedder),
        patch(f"{_ANSWER}.hybrid_search", AsyncMock(return_value=[])),
        patch(f"{_ANSWER}.rank_chunks", return_value=[chunk]),
        patch(f"{_AGENT}.get_embedder", return_value=embedder),
        patch(f"{module}.PersistedSpendGuard.from_settings", return_value=guard),
        patch(f"{module}.build_provider", return_value=provider),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/v1/chat", json={"message": "how to deploy?"})

    try:
        assert '"done"' in resp.text
        assert set(held) == {0}
        assert get_engine().pool.checkedout() == 0  # type: ignore[attr-defined]
    finally:
        await get_engine().dispose()
        reset_engine()
        reset_onestop_settings()
