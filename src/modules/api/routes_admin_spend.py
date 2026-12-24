"""Admin spend-observability routes (R0.11, ARCHITECTURE D-22).

Endpoints
---------
GET /api/v1/admin/spend
    Per-day call totals from ``llm_calls`` for the last *days* days, plus the
    current ``PersistedSpendGuard`` status (totals, caps, kill switch).

POST /api/v1/admin/spend/kill-switch
    Toggle the LLM kill switch on or off.  The guard blocks all subsequent
    ``AnswerLLMTool.execute`` calls while the switch is enabled.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import get_db_conn, require_admin, verify_csrf
from src.modules.platform.audit import record as audit_record
from src.modules.platform.auth import UserRow
from src.modules.platform.spend import SPEND_CAPS_KEY, PersistedSpendGuard
from src.modules.platform.tables import t_audit_log, t_feedback, t_settings_kv

__all__ = ["router_admin_spend"]

router_admin_spend = APIRouter(prefix="/api/v1/admin", tags=["admin"])

_SPEND_BY_DAY_SQL = sa.text(
    """
    SELECT
        day,
        purpose,
        COUNT(*) AS call_count,
        SUM(input_tokens) AS input_tokens,
        SUM(output_tokens) AS output_tokens,
        CAST(SUM(cost_usd) AS FLOAT) AS cost_usd
    FROM onestop.llm_calls
    WHERE day >= CURRENT_DATE - (:days)::int * INTERVAL '1 day'
    GROUP BY day, purpose
    ORDER BY day DESC, purpose
    """
)


class KillSwitchBody(BaseModel):
    """Body for POST /admin/spend/kill-switch."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool


class SpendCapsBody(BaseModel):
    """Body for PUT /admin/spend/caps."""

    model_config = ConfigDict(extra="forbid")

    day_cap_usd: float = Field(ge=0.0, le=10_000.0)
    month_cap_usd: float = Field(ge=0.0, le=100_000.0)


@router_admin_spend.get("/spend")
async def get_spend(
    days: int = Query(default=7, ge=1, le=90),
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Return per-day LLM spend totals and the current guard status.

    Args:
        days: Number of past days to include (1–90).
        admin: Requires admin role; injected via ``require_admin``.
        conn: Database connection.

    Returns:
        A dict with ``rows`` (list of per-day aggregates) and ``guard``
        (current day/month totals, caps, and kill-switch state).
    """
    _ = admin
    result = await conn.execute(_SPEND_BY_DAY_SQL, {"days": days})
    rows = [
        {
            "day": str(row["day"]),
            "purpose": row["purpose"],
            "call_count": int(row["call_count"]),
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "cost_usd": float(row["cost_usd"]),
        }
        for row in result.mappings().fetchall()
    ]

    guard = PersistedSpendGuard.from_settings()
    status = await guard.status(conn)

    return {
        "rows": rows,
        "guard": {
            "day_spent_usd": float(status.day_usd),
            "month_spent_usd": float(status.month_usd),
            "day_cap_usd": float(status.day_cap_usd),
            "month_cap_usd": float(status.month_cap_usd),
            "kill_switch": status.kill_switch,
        },
    }


@router_admin_spend.post("/spend/kill-switch")
async def set_kill_switch(
    body: KillSwitchBody,
    admin: UserRow = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, bool]:
    """Enable or disable the LLM kill switch.

    When enabled, all subsequent ``AnswerLLMTool.execute`` calls raise
    ``CapExceededError`` with ``reason="kill_switch"`` until the switch is
    disabled again.

    Args:
        body: ``{"enabled": true/false}``
        admin: Requires admin role; also provides the actor id for auditing.
        _csrf: CSRF validation side-effect.
        conn: Database connection inside an active transaction.

    Returns:
        ``{"kill_switch": <new state>}``
    """
    guard = PersistedSpendGuard.from_settings()
    await guard.set_kill_switch(conn, body.enabled, actor_id=admin.id)
    await audit_record(
        conn,
        action="spend.kill_switch",
        target="settings:llm.kill_switch",
        actor_user_id=admin.id,
        detail={"kill_switch": body.enabled},
    )
    return {"kill_switch": body.enabled}


@router_admin_spend.put("/spend/caps")
async def update_spend_caps(
    body: SpendCapsBody,
    admin: UserRow = Depends(require_admin),
    _csrf: None = Depends(verify_csrf),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, float]:
    """Persist editable daily and monthly spend caps in ``settings_kv``."""
    if body.day_cap_usd > body.month_cap_usd:
        raise HTTPException(
            status_code=422,
            detail="day_cap_usd cannot exceed month_cap_usd",
        )
    value = {
        "day_cap_usd": body.day_cap_usd,
        "month_cap_usd": body.month_cap_usd,
    }
    ins = pg_insert(t_settings_kv).values(
        key=SPEND_CAPS_KEY,
        value=value,
        updated_by=admin.id,
    )
    await conn.execute(
        ins.on_conflict_do_update(
            index_elements=["key"],
            set_={
                "value": ins.excluded.value,
                "updated_by": ins.excluded.updated_by,
                "updated_at": sa.text("now()"),
            },
        )
    )
    await conn.execute(
        sa.insert(t_audit_log).values(
            actor_user_id=admin.id,
            action="spend.caps_updated",
            target="spend_caps",
            detail=value,
        )
    )
    return value


@router_admin_spend.get("/feedback")
async def list_feedback(
    limit: int = Query(default=50, ge=1, le=200),
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, Any]]:
    """Return recent user feedback rows for admin review."""
    _ = admin
    res = await conn.execute(
        sa.select(
            t_feedback.c.id,
            t_feedback.c.message_id,
            t_feedback.c.user_id,
            t_feedback.c.rating,
            t_feedback.c.reason,
            t_feedback.c.question_text,
            t_feedback.c.answer_text,
            t_feedback.c.created_at,
        )
        .order_by(t_feedback.c.created_at.desc())
        .limit(limit)
    )
    return [
        {
            "id": str(row["id"]),
            "message_id": str(row["message_id"]) if row["message_id"] else None,
            "user_id": str(row["user_id"]) if row["user_id"] else None,
            "rating": int(row["rating"]),
            "reason": row["reason"],
            "question_text": row["question_text"],
            "answer_text": row["answer_text"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        }
        for row in res.mappings().fetchall()
    ]
