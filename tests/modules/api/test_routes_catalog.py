"""Unit tests for /api/v1/admin/cards routes (R1.11).

Unit tests call route handlers directly with mocked dependencies so no
running Postgres is required.  Integration tests are marked
``@pytest.mark.integration`` and excluded from the verify gate.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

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
    async def test_saves_answer_and_returns_completion_state(self) -> None:
        from src.modules.api.routes_catalog import HandoverAnswerBody, save_handover_answer
        from src.modules.catalog.schemas import HANDOVER_QUESTIONS

        conn = _make_conn()
        # save_answer calls execute twice (delete + insert); get_handover_state once
        conn.execute.return_value = MagicMock()

        # Mock get_handover_state to return all answers (complete)
        all_answers = dict.fromkeys(HANDOVER_QUESTIONS, "answer")
        mock_state_result = MagicMock()
        mock_state_result.mappings.return_value = iter(
            [{"question_key": k, "answer": v} for k, v in all_answers.items()]
        )

        # execute is called 3 times: delete, insert, get_handover_state
        conn.execute.side_effect = [
            MagicMock(),
            MagicMock(),
            mock_state_result,
        ]

        body = HandoverAnswerBody(question_key="common_questions", answer="Use python run.py")
        result = await save_handover_answer(
            tool_id=uuid.uuid4(), body=body, admin=_make_admin(), conn=conn
        )

        assert result["ok"] == "saved"
        assert result["complete"] is True

    async def test_unknown_key_returns_422(self) -> None:
        from fastapi import HTTPException

        from src.modules.api.routes_catalog import HandoverAnswerBody, save_handover_answer

        conn = _make_conn()
        body = HandoverAnswerBody(question_key="bad_key", answer="answer")

        with pytest.raises(HTTPException) as exc_info:
            await save_handover_answer(
                tool_id=uuid.uuid4(), body=body, admin=_make_admin(), conn=conn
            )

        assert exc_info.value.status_code == 422
