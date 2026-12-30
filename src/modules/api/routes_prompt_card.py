"""Prompt card endpoint (R2.1 to R2.4) and a placeholder for the upload check (R2.5)."""

from __future__ import annotations

import hashlib
import uuid

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from src.integrations.embeddings.fastembed_local import get_embedder
from src.modules.api.deps import streaming_user
from src.modules.assistant.answer import build_provider
from src.modules.assistant.prompt_card import PromptCardPipeline, PromptCardResult
from src.modules.platform.auth import UserRow
from src.modules.platform.db import transaction
from src.modules.platform.rate_limit import check_and_increment
from src.modules.platform.settings import get_onestop_settings
from src.modules.platform.tables import t_sessions, t_spaces, t_tools

__all__ = ["router_prompt_card"]

router_prompt_card = APIRouter(prefix="/api/v1", tags=["prompt card"])

MAX_PER_MINUTE = 10
MAX_PER_DAY = 50


class PromptCardRequest(BaseModel):
    """Body for POST /api/v1/prompt-card."""

    model_config = ConfigDict(extra="forbid")

    problem: str = Field(min_length=1, max_length=4000)
    tool_id: uuid.UUID | None = None


@router_prompt_card.post("/prompt-card")
async def create_prompt_card(
    request: PromptCardRequest,
    http_request: Request,
    user: UserRow = Depends(streaming_user),
) -> PromptCardResult:
    """Return a run guide, a prompt card or an honest no for the user's problem.

    The answer can take a minute, so no database connection is held meanwhile.
    """
    async with transaction() as conn:
        allowed = await check_and_increment(
            conn, f"prompt_card:{user.id}", MAX_PER_MINUTE, 60
        ) and await check_and_increment(conn, f"prompt_card_day:{user.id}", MAX_PER_DAY, 86_400)
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many requests. Please wait.")

    token = http_request.cookies.get("session") or http_request.headers.get("X-Session-Token", "")
    async with transaction() as conn:
        space_id = await conn.scalar(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
        if space_id is None:
            raise HTTPException(status_code=503, detail="No tools have been added yet.")
        if request.tool_id is not None:
            tool = await conn.scalar(
                sa.select(t_tools.c.id).where(
                    t_tools.c.id == request.tool_id, t_tools.c.space_id == space_id
                )
            )
            if tool is None:
                raise HTTPException(status_code=404, detail="This tool no longer exists.")
        session_id = await conn.scalar(
            sa.select(t_sessions.c.id).where(
                t_sessions.c.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )

    settings = get_onestop_settings()
    pipeline = PromptCardPipeline(
        connect=transaction,
        embedder=get_embedder(settings.embedding_model),
        make_provider=lambda: build_provider(settings),
        settings=settings,
    )
    return await pipeline.run(
        request.problem,
        space_id=space_id,
        tool_id=request.tool_id,
        can_see_restricted=user.role == "admin",
        session_id=session_id,
    )


@router_prompt_card.post("/tools/evaluate", status_code=501)
async def evaluate_upload(user: UserRow = Depends(streaming_user)) -> dict[str, str]:
    """Say that checking a changed tool is not built yet (R2.5, D-33).

    It accepts no file on purpose: the safety rules for uploads come with the real one.
    """
    _ = user
    return {"detail": "Checking a changed tool is not built yet."}
