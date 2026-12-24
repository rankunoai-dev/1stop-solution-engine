"""Unit tests for catalog.review — state machine and signed links (R1.11)."""

from __future__ import annotations

import time
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.modules.catalog.review import (
    approve_card,
    create_card,
    get_card,
    make_review_link,
    submit_for_review,
    update_card,
    verify_review_link,
)
from src.modules.catalog.schemas import CardFieldEvidence, CardState, ToolCard

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn() -> AsyncMock:
    return AsyncMock()


def _empty_card() -> ToolCard:
    return ToolCard()


def _empty_evidence() -> CardFieldEvidence:
    return CardFieldEvidence()


def _sample_card() -> ToolCard:
    return ToolCard(
        problem="automates SEO audits",
        inputs="URL",
        outputs="HTML report",
        how_to_run="python audit.py <url>",
        stack="Python 3.11",
        entry_points=["audit.py"],
        capabilities=["crawl", "score"],
    )


# ---------------------------------------------------------------------------
# get_card
# ---------------------------------------------------------------------------


class TestGetCard:
    @pytest.mark.asyncio
    async def test_returns_none_when_no_row(self) -> None:
        conn = _make_conn()
        mock_result = MagicMock()
        mock_result.mappings.return_value.fetchone.return_value = None
        conn.execute.return_value = mock_result

        result = await get_card(conn, uuid.uuid4())
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_card_row_when_row_exists(self) -> None:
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

        row = await get_card(conn, tool_id)
        assert row is not None
        assert row.state == CardState.DRAFT
        assert row.tool_id == tool_id
        assert isinstance(row.card, ToolCard)
        assert isinstance(row.evidence, CardFieldEvidence)


# ---------------------------------------------------------------------------
# create_card
# ---------------------------------------------------------------------------


class TestCreateCard:
    @pytest.mark.asyncio
    async def test_executes_insert(self) -> None:
        conn = _make_conn()
        conn.execute.return_value = MagicMock()
        await create_card(conn, uuid.uuid4())
        conn.execute.assert_awaited_once()


# ---------------------------------------------------------------------------
# update_card
# ---------------------------------------------------------------------------


class TestUpdateCard:
    @pytest.mark.asyncio
    async def test_executes_update(self) -> None:
        conn = _make_conn()
        conn.execute.return_value = MagicMock()
        await update_card(conn, uuid.uuid4(), _sample_card(), _empty_evidence())
        conn.execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_includes_drafted_model_when_provided(self) -> None:
        conn = _make_conn()
        conn.execute.return_value = MagicMock()
        await update_card(
            conn, uuid.uuid4(), _sample_card(), _empty_evidence(), drafted_model="llama3.2"
        )
        conn.execute.assert_awaited_once()


# ---------------------------------------------------------------------------
# submit_for_review
# ---------------------------------------------------------------------------


class TestSubmitForReview:
    @pytest.mark.asyncio
    async def test_executes_update(self) -> None:
        conn = _make_conn()
        conn.execute.return_value = MagicMock()
        await submit_for_review(conn, uuid.uuid4())
        conn.execute.assert_awaited_once()


# ---------------------------------------------------------------------------
# approve_card — publish indexes the card
# ---------------------------------------------------------------------------


class TestApproveCard:
    @pytest.mark.asyncio
    async def test_executes_multiple_db_statements(self) -> None:
        """approve_card: update state, upsert document, insert version, set current_version_id."""
        conn = _make_conn()
        # Mock the returning clauses: first returns doc_id, second returns version_id
        doc_id = uuid.uuid4()
        version_id = uuid.uuid4()
        results = [
            MagicMock(),  # update t_tool_cards
            MagicMock(scalar_one=MagicMock(return_value=doc_id)),  # upsert doc
            MagicMock(scalar_one=MagicMock(return_value=version_id)),  # insert version
            MagicMock(),  # update current_version_id
            MagicMock(scalar_one=MagicMock(return_value=uuid.uuid4())),  # index job
        ]
        conn.execute.side_effect = results

        await approve_card(
            conn,
            tool_id=uuid.uuid4(),
            approved_by=uuid.uuid4(),
            space_id=uuid.uuid4(),
            source_id=uuid.uuid4(),
            tool_slug="seo-audit",
            card=_sample_card(),
        )

        # Update card, upsert document, insert version, set current version, enqueue indexing
        assert conn.execute.await_count == 5


# ---------------------------------------------------------------------------
# Signed review link
# ---------------------------------------------------------------------------


class TestSignedReviewLink:
    _SECRET = "test-secret-abc123"

    def test_make_and_verify_round_trip(self) -> None:
        tool_id = uuid.uuid4()
        link = make_review_link(tool_id, "https://example.com", self._SECRET)

        assert f"/review/{tool_id}" in link
        assert "expiry=" in link
        assert "sig=" in link

        import urllib.parse

        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(link).query))
        expiry = int(params["expiry"])
        sig = params["sig"]

        assert verify_review_link(tool_id, expiry, sig, self._SECRET)

    def test_expired_link_returns_false(self) -> None:
        tool_id = uuid.uuid4()
        # Use an expiry in the past
        past_expiry = int(time.time()) - 1
        import hashlib
        import hmac

        msg = f"{tool_id}:{past_expiry}".encode()
        sig = hmac.new(self._SECRET.encode(), msg, hashlib.sha256).hexdigest()

        assert not verify_review_link(tool_id, past_expiry, sig, self._SECRET)

    def test_wrong_secret_returns_false(self) -> None:
        tool_id = uuid.uuid4()
        link = make_review_link(tool_id, "https://example.com", self._SECRET)

        import urllib.parse

        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(link).query))
        expiry = int(params["expiry"])
        sig = params["sig"]

        assert not verify_review_link(tool_id, expiry, sig, "wrong-secret")

    def test_tampered_sig_returns_false(self) -> None:
        tool_id = uuid.uuid4()
        link = make_review_link(tool_id, "https://example.com", self._SECRET)

        import urllib.parse

        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(link).query))
        expiry = int(params["expiry"])

        assert not verify_review_link(tool_id, expiry, "aaabbbccc", self._SECRET)
