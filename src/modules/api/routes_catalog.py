"""Admin catalog routes — tool cards and handover questionnaire (R1.11).

Endpoints
---------
GET  /api/v1/admin/cards              List all tools with card state.
GET  /api/v1/admin/cards/{tool_id}    Get card detail and evidence.
PUT  /api/v1/admin/cards/{tool_id}    Update card fields (draft state only).
POST /api/v1/admin/cards/{tool_id}/submit   Submit for review.
POST /api/v1/admin/cards/{tool_id}/approve  Approve and publish.
GET  /api/v1/admin/cards/{tool_id}/handover  Get handover Q&A state.
POST /api/v1/admin/cards/{tool_id}/handover  Save one handover answer.
"""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import get_db_conn, require_admin, verify_csrf
from src.modules.catalog import handover as handover_ops
from src.modules.catalog import review as review_ops
from src.modules.catalog.schemas import (
    HANDOVER_QUESTIONS,
    CardFieldEvidence,
    ToolCard,
)
from src.modules.platform.auth import UserRow
from src.modules.platform.tables import t_sources, t_spaces, t_tool_cards, t_tools

__all__ = ["router_catalog"]

router_catalog = APIRouter(prefix="/api/v1/admin/cards", tags=["catalog"])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class UpdateCardBody(BaseModel):
    """Body for PUT /cards/{tool_id}."""

    model_config = ConfigDict(extra="forbid")

    card: dict[str, object]
    evidence: dict[str, object]


class HandoverAnswerBody(BaseModel):
    """Body for POST /cards/{tool_id}/handover."""

    model_config = ConfigDict(extra="forbid")

    question_key: str
    answer: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _require_tool(conn: AsyncConnection, tool_id: uuid.UUID) -> dict[str, Any]:
    """Fetch the tool row; raise 404 if missing."""
    result = await conn.execute(sa.select(t_tools).where(t_tools.c.id == tool_id))
    row = result.mappings().fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    return dict(row)


async def _ensure_card(conn: AsyncConnection, tool_id: uuid.UUID) -> None:
    """Create a draft card row if none exists."""
    await review_ops.create_card(conn, tool_id)


async def _get_space_and_source(
    conn: AsyncConnection, tool_id: uuid.UUID
) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """Return (space_id, source_id) for *tool_id*; either may be None."""
    space_result = await conn.execute(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    space_id = space_result.scalar_one_or_none()
    if space_id is None:
        return None, None

    # Cards and FAQs get a source of their own.  Under the tool's repo source the
    # next sync would delete them, because they are not files in the repo.
    source_result = await conn.execute(  # type: ignore[unreachable]
        sa.select(t_sources.c.id)
        .where(t_sources.c.tool_id == tool_id, t_sources.c.kind == "manual")
        .order_by(t_sources.c.created_at.asc())
        .limit(1)
    )
    source_id = source_result.scalar_one_or_none()
    if source_id is None:
        created = await conn.execute(
            sa.insert(t_sources)
            .values(space_id=space_id, tool_id=tool_id, kind="manual", status="active")
            .returning(t_sources.c.id)
        )
        source_id = created.scalar_one()
    return space_id, source_id


# ---------------------------------------------------------------------------
# GET /cards — list all tools with card state
# ---------------------------------------------------------------------------


@router_catalog.get("")
async def list_cards(
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, Any]]:
    """List every tool alongside its card state (or ``none`` if no card yet)."""
    _ = admin
    stmt = (
        sa.select(
            t_tools.c.id,
            t_tools.c.name,
            t_tools.c.slug,
            t_tool_cards.c.state,
        )
        .join(t_tool_cards, t_tools.c.id == t_tool_cards.c.tool_id, isouter=True)
        .order_by(t_tools.c.name.asc())
    )
    result = await conn.execute(stmt)
    return [
        {
            "tool_id": str(row["id"]),
            "name": row["name"],
            "slug": row["slug"],
            "state": row["state"] or "none",
        }
        for row in result.mappings()
    ]


# ---------------------------------------------------------------------------
# GET /cards/{tool_id} — card detail
# ---------------------------------------------------------------------------


@router_catalog.get("/{tool_id}")
async def get_card(
    tool_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Return the card detail for *tool_id*; 404 if no card exists."""
    _ = admin
    card_row = await review_ops.get_card(conn, tool_id)
    if card_row is None:
        raise HTTPException(status_code=404, detail="Card not found")
    return {
        "tool_id": str(card_row.tool_id),
        "state": card_row.state,
        "card": card_row.card.model_dump(),
        "evidence": card_row.evidence.model_dump(),
        "drafted_model": card_row.drafted_model,
        "version": card_row.version,
    }


# ---------------------------------------------------------------------------
# PUT /cards/{tool_id} — update card fields (draft only)
# ---------------------------------------------------------------------------


@router_catalog.put(
    "/{tool_id}",
    dependencies=[Depends(verify_csrf)],
)
async def update_card(
    tool_id: uuid.UUID,
    body: UpdateCardBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, str]:
    """Update card fields.  Only allowed while the card is in ``draft`` state."""
    _ = admin
    await _require_tool(conn, tool_id)
    await _ensure_card(conn, tool_id)
    card_row = await review_ops.get_card(conn, tool_id)
    if card_row is not None and card_row.state != "draft":
        raise HTTPException(
            status_code=422,
            detail=f"Card is in '{card_row.state}' state; must be 'draft' to update",
        )
    try:
        card = ToolCard.model_validate(body.card)
        evidence = CardFieldEvidence.model_validate(body.evidence)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await review_ops.update_card(conn, tool_id, card, evidence)
    return {"ok": "updated"}


# ---------------------------------------------------------------------------
# POST /cards/{tool_id}/submit — draft → in_review
# ---------------------------------------------------------------------------


@router_catalog.post(
    "/{tool_id}/submit",
    dependencies=[Depends(verify_csrf)],
)
async def submit_for_review(
    tool_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, str]:
    """Submit the draft card for review."""
    _ = admin
    await _require_tool(conn, tool_id)
    card_row = await review_ops.get_card(conn, tool_id)
    if card_row is None:
        raise HTTPException(status_code=404, detail="Card not found")
    if card_row.state != "draft":
        raise HTTPException(
            status_code=422,
            detail=f"Card is in '{card_row.state}' state; must be 'draft' to submit",
        )
    await review_ops.submit_for_review(conn, tool_id)
    return {"ok": "submitted"}


# ---------------------------------------------------------------------------
# POST /cards/{tool_id}/approve — in_review → published
# ---------------------------------------------------------------------------


@router_catalog.post(
    "/{tool_id}/approve",
    dependencies=[Depends(verify_csrf)],
)
async def approve_card(
    tool_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, str]:
    """Approve the card and publish it (writes the card document for indexing)."""
    tool = await _require_tool(conn, tool_id)
    card_row = await review_ops.get_card(conn, tool_id)
    if card_row is None:
        raise HTTPException(status_code=404, detail="Card not found")
    if card_row.state != "in_review":
        raise HTTPException(
            status_code=422,
            detail=f"Card is in '{card_row.state}' state; must be 'in_review' to approve",
        )

    space_id, source_id = await _get_space_and_source(conn, tool_id)
    if space_id is None or source_id is None:
        # Can't write a document without a source; still mark as published.
        await conn.execute(
            sa.update(t_tool_cards)
            .where(t_tool_cards.c.tool_id == tool_id)
            .values(
                state="published",
                approved_by=admin.id,
                approved_at=sa.text("now()"),
                updated_at=sa.text("now()"),
            )
        )
        return {"ok": "published_no_source"}

    await review_ops.approve_card(
        conn,
        tool_id=tool_id,
        approved_by=admin.id,
        space_id=space_id,
        source_id=source_id,
        tool_slug=str(tool["slug"]),
        card=card_row.card,
    )
    return {"ok": "published"}


# ---------------------------------------------------------------------------
# POST /cards/{tool_id}/revise — in_review or published → draft
# ---------------------------------------------------------------------------


@router_catalog.post(
    "/{tool_id}/revise",
    dependencies=[Depends(verify_csrf)],
)
async def revise_card(
    tool_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, str]:
    """Reopen a card for editing: send it back from review, or correct it."""
    _ = admin
    await _require_tool(conn, tool_id)
    if not await review_ops.reopen_card(conn, tool_id):
        raise HTTPException(
            status_code=422, detail="Card must be 'in_review' or 'published' to revise"
        )
    return {"ok": "draft"}


# ---------------------------------------------------------------------------
# GET /cards/{tool_id}/handover — handover Q&A state
# ---------------------------------------------------------------------------


@router_catalog.get("/{tool_id}/handover")
async def get_handover(
    tool_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Return the handover questions and any existing answers."""
    _ = admin
    answers = await handover_ops.get_handover_state(conn, tool_id)
    return {
        "tool_id": str(tool_id),
        "complete": handover_ops.is_handover_complete(answers),
        "questions": [
            {
                "key": key,
                "question": text,
                "answer": answers.get(key),
            }
            for key, text in HANDOVER_QUESTIONS.items()
        ],
    }


# ---------------------------------------------------------------------------
# POST /cards/{tool_id}/handover — save one answer
# ---------------------------------------------------------------------------


@router_catalog.post(
    "/{tool_id}/handover",
    dependencies=[Depends(verify_csrf)],
)
async def save_handover_answer(
    tool_id: uuid.UUID,
    body: HandoverAnswerBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Save (or replace) one handover answer.  Returns updated completion state."""
    tool = await _require_tool(conn, tool_id)
    before = await handover_ops.get_handover_state(conn, tool_id)
    try:
        await handover_ops.save_answer(conn, tool_id, body.question_key, body.answer, admin.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    answers = await handover_ops.get_handover_state(conn, tool_id)
    complete = handover_ops.is_handover_complete(answers)
    if complete:
        space_id, source_id = await _get_space_and_source(conn, tool_id)
        if space_id is not None and source_id is not None:
            # All answers when the form is first completed, then only the edited one.
            changed = {k: v for k, v in answers.items() if v != before.get(k)}
            to_publish = changed if handover_ops.is_handover_complete(before) else answers
            await handover_ops.create_faq_documents(
                conn, tool_id, space_id, source_id, str(tool["slug"]), to_publish
            )
    return {"ok": "saved", "complete": complete}
