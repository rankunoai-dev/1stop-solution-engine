"""Unit tests for /api/v1/admin/cards routes (R1.11).

Unit tests call route handlers directly with mocked dependencies so no
running Postgres is required.  Integration tests are marked
``@pytest.mark.integration`` and excluded from the verify gate.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.modules.platform.auth import UserRow

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_admin() -> UserRow:
    return UserRow(
        id=uuid.uuid4(),
        email="admin@rankuno.com",
        display_name="Admin",
        role="admin",
        is_active=True,
    )


def _make_staff() -> UserRow:
    return UserRow(
        id=uuid.uuid4(),
        email="staff@rankuno.com",
        display_name="Staff",
        role="staff",
        is_active=True,
    )


def _make_conn() -> AsyncMock:
    return AsyncMock()


# ---------------------------------------------------------------------------
# list_cards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestListCards:
    async def test_returns_list(self) -> None:
        from src.modules.api.routes_catalog import list_cards

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value = iter(
            [
                {
                    "id": uuid.uuid4(),
                    "name": "SEO Audit",
                    "slug": "seo-audit",
                    "state": "draft",
                },
            ]
        )
        conn.execute.return_value = mock_result

        result = await list_cards(admin=_make_admin(), conn=conn)

        assert len(result) == 1
        assert result[0]["name"] == "SEO Audit"
        assert result[0]["state"] == "draft"

    async def test_none_state_becomes_none_string(self) -> None:
        from src.modules.api.routes_catalog import list_cards

        conn = _make_conn()
        mock_result = MagicMock()
        tool_id = uuid.uuid4()
        mock_result.mappings.return_value = iter(
            [{"id": tool_id, "name": "Tool", "slug": "t", "state": None}]
        )
        conn.execute.return_value = mock_result

        result = await list_cards(admin=_make_admin(), conn=conn)
        assert result[0]["state"] == "none"


# ---------------------------------------------------------------------------
# get_card
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetCard:
    async def test_returns_404_when_no_card(self) -> None:
        from fastapi import HTTPException

        from src.modules.api.routes_catalog import get_card

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchone.return_value = None
        conn.execute.return_value = mock_result

        with pytest.raises(HTTPException) as exc_info:
            await get_card(tool_id=uuid.uuid4(), admin=_make_admin(), conn=conn)

        assert exc_info.value.status_code == 404

    async def test_returns_card_detail(self) -> None:
        from src.modules.api.routes_catalog import get_card

        tool_id = uuid.uuid4()
        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchone.return_value = {
            "tool_id": tool_id,
            "state": "draft",
            "card": {},
            "evidence": {},
            "drafted_model": None,
            "version": 1,
        }
        conn.execute.return_value = mock_result

        result = await get_card(tool_id=tool_id, admin=_make_admin(), conn=conn)

        assert result["state"] == "draft"
        assert result["version"] == 1


# ---------------------------------------------------------------------------
# get_handover
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetHandover:
    async def test_returns_all_questions(self) -> None:
        from src.modules.api.routes_catalog import get_handover
        from src.modules.catalog.schemas import HANDOVER_QUESTIONS

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value = iter([])
        conn.execute.return_value = mock_result

        result = await get_handover(tool_id=uuid.uuid4(), admin=_make_admin(), conn=conn)

        assert result["complete"] is False
        assert len(result["questions"]) == len(HANDOVER_QUESTIONS)
        assert all(q["answer"] is None for q in result["questions"])

    async def test_answered_question_has_answer(self) -> None:
        from src.modules.api.routes_catalog import get_handover

        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value = iter(
            [{"question_key": "common_questions", "answer": "Use python run.py"}]
        )
        conn.execute.return_value = mock_result

        result = await get_handover(tool_id=uuid.uuid4(), admin=_make_admin(), conn=conn)

        answered = [q for q in result["questions"] if q["key"] == "common_questions"]
        assert answered[0]["answer"] == "Use python run.py"


# ---------------------------------------------------------------------------
# save_handover_answer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSaveHandoverAnswer:
    @staticmethod
    async def _save(
        before: dict[str, str], after: dict[str, str], key: str
    ) -> tuple[dict[str, object], AsyncMock]:
        from src.modules.api import routes_catalog as routes

        publish = AsyncMock()
        with (
            patch.object(routes, "_require_tool", AsyncMock(return_value={"slug": "seo"})),
            patch.object(
                routes,
                "_get_space_and_source",
                AsyncMock(return_value=(uuid.uuid4(), uuid.uuid4())),
            ),
            patch.object(
                routes.handover_ops, "get_handover_state", AsyncMock(side_effect=[before, after])
            ),
            patch.object(routes.handover_ops, "create_faq_documents", publish),
        ):
            result = await routes.save_handover_answer(
                tool_id=uuid.uuid4(),
                body=routes.HandoverAnswerBody(question_key=key, answer="new"),
                admin=_make_admin(),
                conn=_make_conn(),
            )
        return result, publish

    async def test_last_answer_publishes_all_faqs(self) -> None:
        from src.modules.catalog.schemas import HANDOVER_QUESTIONS

        after = dict.fromkeys(HANDOVER_QUESTIONS, "answer")
        before = {k: v for k, v in after.items() if k != "common_questions"}
        result, publish = await self._save(before, after, "common_questions")

        assert result == {"ok": "saved", "complete": True}
        assert publish.await_args is not None
        assert publish.await_args.args[-1] == after

    async def test_later_edit_publishes_only_that_faq(self) -> None:
        from src.modules.catalog.schemas import HANDOVER_QUESTIONS

        before = dict.fromkeys(HANDOVER_QUESTIONS, "answer")
        after = {**before, "limitations": "new"}
        _, publish = await self._save(before, after, "limitations")

        assert publish.await_args is not None
        assert publish.await_args.args[-1] == {"limitations": "new"}

    async def test_incomplete_form_publishes_nothing(self) -> None:
        result, publish = await self._save({}, {"limitations": "new"}, "limitations")
        assert result["complete"] is False
        publish.assert_not_awaited()

    async def test_unknown_key_returns_422(self) -> None:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            await self._save({}, {}, "bad_key")
        assert exc_info.value.status_code == 422
