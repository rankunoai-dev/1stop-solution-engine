"""Unit tests for feedback_score ranking, editable spend caps, and admin feedback."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from src.modules.api.app import create_app
from src.modules.api.deps import current_user, get_db_conn, require_admin, verify_csrf
from src.modules.platform.auth import UserRow
from src.modules.retrieval.hybrid import ChunkMatch
from src.modules.retrieval.ranking import RankingWeights, rank_chunks


def _match(feedback_score: float, rrf: float = 0.05) -> ChunkMatch:
    return ChunkMatch(
        chunk_id=uuid.uuid4(),
        rrf_score=rrf,
        tool_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        ordinal=0,
        heading_path=[],
        text="content",
        token_count=10,
        doc_type="guide",
        doc_date=None,
        authoritative=False,
        restricted=False,
        document_id=uuid.uuid4(),
        path="docs/g.md",
        title="Guide",
        adr_status=None,
        feedback_score=feedback_score,
    )


def _admin_client(conn: AsyncMock) -> TestClient:
    admin = UserRow(
        id=uuid.uuid4(),
        email="admin@rankuno.com",
        display_name="Admin",
        role="admin",
        is_active=True,
    )
    app = create_app()
    app.dependency_overrides[current_user] = lambda: admin
    app.dependency_overrides[require_admin] = lambda: admin
    app.dependency_overrides[verify_csrf] = lambda: None
    app.dependency_overrides[get_db_conn] = lambda: conn
    return TestClient(app)


class TestFeedbackScoreRanking:
    def test_positive_feedback_outranks_negative(self) -> None:
        neg = _match(feedback_score=-2.0)
        pos = _match(feedback_score=2.0)
        ranked = rank_chunks([neg, pos], RankingWeights(feedback_weight=0.1))
        assert ranked[0].chunk_id == pos.chunk_id
        assert ranked[0].score > ranked[1].score

    def test_feedback_multiplier_is_clamped(self) -> None:
        extreme_pos = _match(feedback_score=1000.0, rrf=1.0)
        extreme_neg = _match(feedback_score=-1000.0, rrf=1.0)
        ranked = rank_chunks([extreme_pos, extreme_neg], RankingWeights(feedback_weight=0.5))
        assert ranked[0].score == 1.5
        assert ranked[1].score == 0.5


class TestAdminSpendCapsAndFeedback:
    def test_update_spend_caps_rejects_day_gt_month(self) -> None:
        client = _admin_client(AsyncMock())
        resp = client.put(
            "/api/v1/admin/spend/caps",
            json={"day_cap_usd": 20.0, "month_cap_usd": 10.0},
        )
        assert resp.status_code == 422

    def test_update_spend_caps_persists_and_audits(self) -> None:
        conn = AsyncMock()
        client = _admin_client(conn)
        resp = client.put(
            "/api/v1/admin/spend/caps",
            json={"day_cap_usd": 5.0, "month_cap_usd": 50.0},
        )
        assert resp.status_code == 200
        assert resp.json() == {"day_cap_usd": 5.0, "month_cap_usd": 50.0}
        assert conn.execute.await_count == 2

    def test_list_feedback_returns_serialized_rows(self) -> None:
        now = datetime.now(UTC)
        res = MagicMock()
        res.mappings.return_value.fetchall.return_value = [
            {
                "id": uuid.uuid4(),
                "message_id": uuid.uuid4(),
                "user_id": uuid.uuid4(),
                "rating": -1,
                "reason": "Outdated",
                "question_text": "How to deploy?",
                "answer_text": "Old steps",
                "created_at": now,
            }
        ]
        conn = AsyncMock()
        conn.execute.return_value = res
        client = _admin_client(conn)
        resp = client.get("/api/v1/admin/feedback")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        assert body[0]["rating"] == -1
        assert body[0]["reason"] == "Outdated"
        assert body[0]["created_at"] == now.isoformat()
