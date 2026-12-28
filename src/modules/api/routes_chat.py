"""Chat and conversation endpoints (R1.12, ARCHITECTURE §8.3).

Endpoints
---------
POST   /api/v1/chat
    Stream an answer as Server-Sent Events.  Calls ``answer_stream`` which
    handles retrieval, spend guard, LLM streaming and persistence.

GET    /api/v1/conversations
    List the authenticated user's 20 most recent conversations.

GET    /api/v1/conversations/{conversation_id}
    Return one conversation with all messages and their citations.

POST   /api/v1/conversations/{conversation_id}/feedback
    Submit a thumbs-up / thumbs-down rating for a conversation.

Rate limiting
-------------
POST /api/v1/chat is limited to 20 requests per 60 seconds per user.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import AsyncGenerator

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import current_user, get_db_conn, streaming_user, verify_csrf
from src.modules.assistant.answer import answer_stream
from src.modules.assistant.events import ErrorEvent, encode_sse
from src.modules.platform.auth import UserRow
from src.modules.platform.db import get_engine
from src.modules.platform.rate_limit import check_and_increment
from src.modules.platform.tables import (
    t_chunks,
    t_citations,
    t_conversations,
    t_document_versions,
    t_documents,
    t_feedback,
    t_messages,
    t_sessions,
    t_tools,
)

__all__ = ["finish_running_answers", "router_chat", "router_conversations"]

_logger = logging.getLogger(__name__)

router_chat = APIRouter(prefix="/api/v1", tags=["chat"])
router_conversations = APIRouter(prefix="/api/v1", tags=["conversations"])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class ChatRequest(BaseModel):
    """Body for POST /api/v1/chat."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    conversation_id: uuid.UUID | None = None
    scope_tool_id: uuid.UUID | None = None


class FeedbackRequest(BaseModel):
    """Body for POST /api/v1/conversations/{id}/feedback."""

    model_config = ConfigDict(extra="forbid")

    rating: int = Field(..., description="Must be -1 or 1")
    reason: str | None = Field(default=None, max_length=2000)
    message_id: uuid.UUID | None = Field(
        default=None, description="Answer being rated; defaults to the latest one"
    )

    @property
    def validated_rating(self) -> int:
        """Return the rating after validating it is -1 or 1."""
        if self.rating not in (-1, 1):
            msg = "rating must be -1 or 1"
            raise ValueError(msg)
        return self.rating


# ---------------------------------------------------------------------------
# Chat endpoint
# ---------------------------------------------------------------------------


# Answers being written.  The set keeps the tasks alive when a reader leaves.
_running_answers: set[asyncio.Task[None]] = set()


async def _finish_in_background(events: AsyncGenerator[str, None]) -> AsyncGenerator[str, None]:
    """Yield *events*, and let them finish even if the reader goes away.

    A closed tab would otherwise stop the answer half way: the AI call is paid
    for, but nothing is saved in the conversation.
    """
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def _run() -> None:
        try:
            async for event in events:
                queue.put_nowait(event)
        except Exception:
            _logger.exception("Chat answer failed")
            queue.put_nowait(
                encode_sse(ErrorEvent(code="internal_error", detail="The answer failed."))
            )
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(_run())
    _running_answers.add(task)
    task.add_done_callback(_running_answers.discard)
    while (event := await queue.get()) is not None:
        yield event


async def finish_running_answers(timeout_s: float = 8.0) -> None:
    """Give unfinished answers a moment at shutdown, then stop them."""
    tasks = set(_running_answers)
    if not tasks:
        return
    _, unfinished = await asyncio.wait(tasks, timeout=timeout_s)
    for task in unfinished:
        task.cancel()
    await asyncio.gather(*unfinished, return_exceptions=True)


@router_chat.post("/chat")
async def chat(
    request: ChatRequest,
    http_request: Request,
    user: UserRow = Depends(streaming_user),
) -> StreamingResponse:
    """Stream an LLM answer for *message* as Server-Sent Events.

    Uses its own connections in short steps: one until the question is ready for
    the model and one to save the answer.  None is held while the model writes,
    so slow answers do not use up the connection pool.
    """
    raw_token = http_request.cookies.get("session") or http_request.headers.get(
        "X-Session-Token", ""
    )

    async def answer_events() -> AsyncGenerator[str, None]:
        async with get_engine().connect() as conn:
            # -- Rate limits (20/min and 200/day per user) ---------------------
            allowed_min = await check_and_increment(conn, f"chat:{user.id}", 20, 60)
            allowed_day = (
                await check_and_increment(conn, f"chat_day:{user.id}", 200, 86_400)
                if allowed_min
                else False
            )
            await conn.commit()
            if not allowed_min or not allowed_day:
                yield encode_sse(
                    ErrorEvent(
                        code="rate_limited",
                        detail="Too many requests. Please wait.",
                    )
                )
                return

            if request.scope_tool_id is not None:
                # An old link or bookmark can name a tool that is gone.
                tool = await conn.execute(
                    sa.select(t_tools.c.id).where(t_tools.c.id == request.scope_tool_id)
                )
                if tool.scalar_one_or_none() is None:
                    yield encode_sse(
                        ErrorEvent(
                            code="unknown_tool",
                            detail="This tool no longer exists. Please pick another one.",
                        )
                    )
                    return

            session_id: uuid.UUID | None = None
            if raw_token:
                token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
                sess_res = await conn.execute(
                    sa.select(t_sessions.c.id).where(t_sessions.c.token_hash == token_hash).limit(1)
                )
                sess_row = sess_res.scalar_one_or_none()
                if sess_row is not None:
                    session_id = uuid.UUID(str(sess_row))  # type: ignore[unreachable]

            async for event in answer_stream(
                conn,
                request.message,
                request.conversation_id,
                request.scope_tool_id,
                user.id,
                session_id=session_id,
                is_admin=user.role == "admin",
                reopen=get_engine().connect,
            ):
                yield event

    return StreamingResponse(
        _finish_in_background(answer_events()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Conversation list
# ---------------------------------------------------------------------------


@router_conversations.get("/conversations")
async def list_conversations(
    user: UserRow = Depends(current_user),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, object]]:
    """List the authenticated user's 20 most recent conversations.

    Returns conversations ordered by ``last_message_at`` descending.

    Args:
        user: Authenticated user.
        conn: Database connection.

    Returns:
        List of conversation dicts with ``id``, ``channel``, ``created_at``,
        ``last_message_at``.
    """
    result = await conn.execute(
        sa.select(
            t_conversations.c.id,
            t_conversations.c.channel,
            t_conversations.c.created_at,
            t_conversations.c.last_message_at,
        )
        .where(t_conversations.c.user_id == user.id)
        .order_by(t_conversations.c.last_message_at.desc())
        .limit(20)
    )
    rows = result.mappings().fetchall()
    return [
        {
            "id": str(row["id"]),
            "channel": row["channel"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "last_message_at": (
                row["last_message_at"].isoformat() if row["last_message_at"] else None
            ),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Single conversation with messages
# ---------------------------------------------------------------------------


@router_conversations.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID,
    user: UserRow = Depends(current_user),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, object]:
    """Return one conversation with all messages and their citations.

    Args:
        conversation_id: UUID of the conversation to retrieve.
        user: Authenticated user.
        conn: Database connection.

    Returns:
        Dict with ``id``, ``channel``, and ``messages`` (each with
        ``id``, ``role``, ``content``, ``abstained``, ``cache_hit``,
        ``created_at``, ``citations``).

    Raises:
        HTTPException: 404 if the conversation does not exist or is not
            owned by the authenticated user.
    """  # noqa: D400
    # Check ownership
    conv_result = await conn.execute(
        sa.select(
            t_conversations.c.id,
            t_conversations.c.channel,
            t_conversations.c.created_at,
            t_conversations.c.last_message_at,
        ).where(
            t_conversations.c.id == conversation_id,
            t_conversations.c.user_id == user.id,
        )
    )
    conv_row = conv_result.mappings().fetchone()
    if conv_row is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Load messages
    msg_result = await conn.execute(
        sa.select(
            t_messages.c.id,
            t_messages.c.role,
            t_messages.c.content,
            t_messages.c.abstained,
            t_messages.c.cache_hit,
            t_messages.c.created_at,
        )
        .where(t_messages.c.conversation_id == conversation_id)
        .order_by(t_messages.c.created_at.asc())
    )
    msg_rows = msg_result.mappings().fetchall()

    # Load citations for all assistant messages in one query
    msg_ids = [row["id"] for row in msg_rows]
    citations_by_msg: dict[str, list[dict[str, object]]] = {}
    if msg_ids:
        cit_result = await conn.execute(
            sa.select(
                t_citations.c.message_id,
                t_citations.c.chunk_id,
                t_citations.c.citation_index,
                t_tools.c.name.label("tool"),
                t_documents.c.title,
                t_documents.c.path,
                t_documents.c.url,
                t_chunks.c.heading_path,
                t_chunks.c.doc_date,
            )
            .join(t_chunks, t_chunks.c.id == t_citations.c.chunk_id)
            .join(
                t_document_versions,
                t_document_versions.c.id == t_chunks.c.document_version_id,
            )
            .join(t_documents, t_documents.c.id == t_document_versions.c.document_id)
            .join(t_tools, t_tools.c.id == t_chunks.c.tool_id)
            .where(t_citations.c.message_id.in_(msg_ids))
            .order_by(t_citations.c.citation_index.asc())
        )
        for cit_row in cit_result.mappings():
            key = str(cit_row["message_id"])
            citations_by_msg.setdefault(key, []).append(
                {
                    "label": cit_row["citation_index"],
                    "chunk_id": str(cit_row["chunk_id"]),
                    "tool": cit_row["tool"],
                    "title": cit_row["title"] or "",
                    "path": cit_row["path"],
                    "url": cit_row["url"],
                    "heading_path": list(cit_row["heading_path"] or []),
                    "doc_date": str(cit_row["doc_date"]) if cit_row["doc_date"] else None,
                }
            )

    messages = [
        {
            "id": str(row["id"]),
            "role": row["role"],
            "content": row["content"],
            "abstained": row["abstained"],
            "cache_hit": row["cache_hit"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "citations": citations_by_msg.get(str(row["id"]), []),
        }
        for row in msg_rows
    ]

    return {
        "id": str(conv_row["id"]),
        "channel": conv_row["channel"],
        "messages": messages,
    }


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------


@router_conversations.post("/conversations/{conversation_id}/feedback")
async def submit_feedback(
    conversation_id: uuid.UUID,
    request: FeedbackRequest,
    user: UserRow = Depends(current_user),
    _csrf: None = Depends(verify_csrf),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, object]:
    """Submit thumbs-up / thumbs-down feedback for a conversation.

    Feedback is stored against ``message_id`` when given, otherwise against the
    last assistant message in the conversation.
    Returns 404 if the conversation is not owned by the user; 409 if feedback
    was already submitted.

    Args:
        conversation_id: UUID of the conversation to rate.
        request: Feedback body with ``rating`` (-1 or 1) and optional ``reason``.
        user: Authenticated user.
        conn: Database connection.

    Returns:
        ``{"ok": true}`` on success.

    Raises:
        HTTPException: 400 if the rating is not -1 or 1.
        HTTPException: 404 if the conversation does not exist or is not
            owned by the authenticated user, or has no assistant message.
        HTTPException: 409 if feedback already exists.
    """
    if request.rating not in (-1, 1):
        raise HTTPException(status_code=400, detail="rating must be -1 or 1")

    # Verify ownership
    conv_result = await conn.execute(
        sa.select(t_conversations.c.id).where(
            t_conversations.c.id == conversation_id,
            t_conversations.c.user_id == user.id,
        )
    )
    if conv_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Find the rated message: the one named in the body, else the latest answer.
    msg_query = sa.select(t_messages.c.id).where(
        t_messages.c.conversation_id == conversation_id,
        t_messages.c.role == "assistant",
    )
    if request.message_id is not None:
        msg_query = msg_query.where(t_messages.c.id == request.message_id)
    msg_result = await conn.execute(msg_query.order_by(t_messages.c.created_at.desc()).limit(1))
    msg_id = msg_result.scalar_one_or_none()
    if msg_id is None:
        raise HTTPException(status_code=404, detail="No assistant message in this conversation")

    # Check for duplicate
    existing = await conn.execute(  # type: ignore[unreachable]
        sa.select(t_feedback.c.id).where(
            t_feedback.c.message_id == msg_id,
            t_feedback.c.user_id == user.id,
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Feedback already submitted")

    # Snapshot context for the digest job (no extra round-trip: single query)
    snap_result = await conn.execute(
        sa.text("""
            SELECT
                m_asst.content AS answer_text,
                c.host_tool_id AS tool_id,
                (
                    SELECT m_user.content
                    FROM onestop.messages m_user
                    WHERE m_user.conversation_id = :conv_id
                      AND m_user.role = 'user'
                      AND m_user.created_at <= m_asst.created_at
                    ORDER BY m_user.created_at DESC
                    LIMIT 1
                ) AS question_text
            FROM onestop.messages m_asst
            JOIN onestop.conversations c ON c.id = m_asst.conversation_id
            WHERE m_asst.id = :msg_id
        """),
        {"conv_id": str(conversation_id), "msg_id": str(msg_id)},
    )
    snap = snap_result.mappings().fetchone()

    await conn.execute(
        sa.insert(t_feedback).values(
            message_id=msg_id,
            user_id=user.id,
            rating=request.rating,
            reason=request.reason,
            question_text=snap["question_text"] if snap else None,
            answer_text=snap["answer_text"] if snap else None,
            tool_id=snap["tool_id"] if snap else None,
        )
    )

    return {"ok": True}
