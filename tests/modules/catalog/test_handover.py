"""Unit tests for catalog.handover (R1.11)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.modules.catalog.handover import (
    create_faq_documents,
    get_handover_state,
    is_handover_complete,
    save_answer,
)
from src.modules.catalog.schemas import HANDOVER_QUESTIONS


def _make_conn() -> AsyncMock:
    return AsyncMock()


# ---------------------------------------------------------------------------
# get_handover_state
# ---------------------------------------------------------------------------


class TestGetHandoverState:
    @pytest.mark.asyncio
    async def test_returns_empty_when_no_answers(self) -> None:
        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value = iter([])
        conn.execute.return_value = mock_result

        state = await get_handover_state(conn, uuid.uuid4())
        assert state == {}

    @pytest.mark.asyncio
    async def test_maps_question_key_to_answer(self) -> None:
        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value = iter(
            [
                {"question_key": "common_questions", "answer": "How do I run it?"},
                {"question_key": "limitations", "answer": "Max 100 pages"},
            ]
        )
        conn.execute.return_value = mock_result

        state = await get_handover_state(conn, uuid.uuid4())
        assert state == {
            "common_questions": "How do I run it?",
            "limitations": "Max 100 pages",
        }


# ---------------------------------------------------------------------------
# save_answer
# ---------------------------------------------------------------------------


class TestSaveAnswer:
    @pytest.mark.asyncio
    async def test_valid_key_executes_delete_then_insert(self) -> None:
        conn = _make_conn()
        conn.execute.return_value = MagicMock()

        await save_answer(conn, uuid.uuid4(), "common_questions", "Use python run.py")

        assert conn.execute.await_count == 2  # delete + insert

    @pytest.mark.asyncio
    async def test_unknown_key_raises_value_error(self) -> None:
        conn = _make_conn()
        with pytest.raises(ValueError, match="Unknown question key"):
            await save_answer(conn, uuid.uuid4(), "not_a_real_key", "answer")


# ---------------------------------------------------------------------------
# is_handover_complete
# ---------------------------------------------------------------------------


class TestIsHandoverComplete:
    def test_all_questions_answered_returns_true(self) -> None:
        answers = dict.fromkeys(HANDOVER_QUESTIONS, "answer")
        assert is_handover_complete(answers) is True

    def test_missing_one_question_returns_false(self) -> None:
        keys = list(HANDOVER_QUESTIONS.keys())
        answers = dict.fromkeys(keys[:-1], "answer")
        assert is_handover_complete(answers) is False

    def test_empty_returns_false(self) -> None:
        assert is_handover_complete({}) is False

    def test_extra_keys_still_complete_if_all_required_present(self) -> None:
        answers = dict.fromkeys(HANDOVER_QUESTIONS, "answer")
        answers["extra_key"] = "extra"
        assert is_handover_complete(answers) is True


# ---------------------------------------------------------------------------
# create_faq_documents — handover answer becomes a searchable FAQ
# ---------------------------------------------------------------------------


class TestCreateFaqDocuments:
    @pytest.mark.asyncio
    async def test_creates_one_document_per_answer(self) -> None:
        conn = _make_conn()
        doc_id = uuid.uuid4()
        version_id = uuid.uuid4()

        # Per question: upsert doc, insert version, update current_version_id, enqueue indexing
        conn.execute.side_effect = [
            MagicMock(scalar_one=MagicMock(return_value=doc_id)),
            MagicMock(scalar_one=MagicMock(return_value=version_id)),
            MagicMock(),
            MagicMock(scalar_one=MagicMock(return_value=uuid.uuid4())),  # index job
        ] * 2

        answers = {
            "common_questions": "Run python cli.py",
            "limitations": "Max 50 files",
        }
        count = await create_faq_documents(
            conn,
            tool_id=uuid.uuid4(),
            space_id=uuid.uuid4(),
            source_id=uuid.uuid4(),
            tool_slug="my-tool",
            answers=answers,
        )

        assert count == 2
        assert conn.execute.await_count == 8  # 4 per document × 2 documents

    @pytest.mark.asyncio
    async def test_returns_zero_for_empty_answers(self) -> None:
        conn = _make_conn()
        count = await create_faq_documents(
            conn,
            tool_id=uuid.uuid4(),
            space_id=uuid.uuid4(),
            source_id=uuid.uuid4(),
            tool_slug="my-tool",
            answers={},
        )
        assert count == 0
        conn.execute.assert_not_awaited()
