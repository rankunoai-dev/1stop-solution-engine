"""One chat message answered by the agent, as Server-Sent Events.

Saves the question, lets the agent work, and saves its answer or plan.  No database
connection is held while the AI writes.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import asdict
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import ProviderBusyError
from src.integrations.embeddings.fastembed_local import get_embedder
from src.integrations.llm.base import LLMProvider, Usage
from src.modules.assistant.agent import Activity, Agent, AgentResult, AgentStuckError
from src.modules.assistant.agent_plan import plan_text
from src.modules.assistant.agent_state import AgentState
from src.modules.assistant.answer import (
    _failure_event,
    _get_internal_space_id,
    _get_or_create_conversation,
    _load_history,
    _save_answer,
    _save_question,
    answering,
    build_provider,
)
from src.modules.assistant.events import (
    CapReachedEvent,
    CitationEvent,
    DoneEvent,
    ErrorEvent,
    PlanEvent,
    SourceItem,
    SourcesEvent,
    StatusEvent,
    StepEvent,
    TokenEvent,
    encode_sse,
)
from src.modules.assistant.structured_call import Connect, StructuredLLM
from src.modules.platform.db import transaction
from src.modules.platform.settings import OneStopSettings, get_onestop_settings
from src.modules.platform.spend import CapExceededError, PersistedSpendGuard
from src.modules.platform.tables import t_tools
from src.modules.retrieval.tool_search import QueryEmbedder

__all__ = ["agent_stream"]

_logger = logging.getLogger(__name__)

_CAP_SCOPES = {"day_cap": "day", "month_cap": "month", "kill_switch": "kill_switch"}
_BROKEN = "Something went wrong before the answer was ready. Please try again."
_STUCK = "I could not work out an answer that holds up. Please try again or say it in other words."


async def agent_stream(
    message: str,
    conversation_id_in: uuid.UUID | None,
    scope_tool_id: uuid.UUID | None,
    user_id: uuid.UUID,
    *,
    session_id: uuid.UUID | None = None,
    is_admin: bool = False,
    settings: OneStopSettings | None = None,
    connect: Connect = transaction,
    make_provider: Callable[[OneStopSettings], LLMProvider] | None = None,
    embedder: QueryEmbedder | None = None,
) -> AsyncGenerator[str, None]:
    """Yield the SSE events of one answer.

    Args:
        message: The user's message.
        conversation_id_in: The chat it belongs to, or None for a new one.
        scope_tool_id: The only tool that may be used, if the user picked one.
        user_id: The user.
        session_id: Login session that the cost belongs to.
        is_admin: Whether the user may see restricted documents.
        settings: Settings; the ones of the process by default.
        connect: Opens a short database transaction.
        make_provider: Builds the LLM adapter; the one from the settings by default.
        embedder: Embedding model; the one of the process by default.
    """
    settings = settings or get_onestop_settings()
    yield encode_sse(StatusEvent(state="thinking"))
    chat = ""
    provider: LLMProvider | None = None
    try:
        async with connect() as conn:
            space_id = await _get_internal_space_id(conn)
            chat_id = await _get_or_create_conversation(
                conn, conversation_id_in, user_id, space_id, host_tool_id=scope_tool_id
            )
            await _save_question(conn, chat_id, message)
            earlier = [] if conversation_id_in is None else await _load_history(conn, chat_id)
        chat = str(chat_id)
        with answering(chat_id):
            yield encode_sse(StatusEvent(state="thinking", conversation_id=chat))
            provider = (make_provider or build_provider)(settings)
            llm = StructuredLLM(
                provider,
                PersistedSpendGuard.from_settings(settings),
                connect,
                provider_name=str(settings.llm_provider),
                model_name=settings.llm_model or "llama3.2",
                session_id=session_id,
                conversation_id=chat_id,
            )
            agent = Agent(
                llm,
                connect,
                embedder or get_embedder(settings.embedding_model),
                space_id=space_id,
                scope_tool_id=scope_tool_id,
                can_see_restricted=is_admin,
            )
            done: list[Activity] = []
            async for item in agent.run(message, earlier):
                if isinstance(item, Activity):
                    done.append(item)
                    yield encode_sse(
                        StepEvent(kind=item.kind, text=item.text, conversation_id=chat)
                    )
                    continue
                async with connect() as conn:
                    events = await _save(conn, chat_id, item, done, llm.spent, agent.state)
                for event in events:
                    yield event
    except CapExceededError as exc:
        scope = _CAP_SCOPES.get(exc.reason, "day")
        yield encode_sse(CapReachedEvent(scope=scope, conversation_id=chat))
        yield encode_sse(DoneEvent(conversation_id=chat))
    except AgentStuckError:
        _logger.warning("The agent found no answer that holds up (conversation=%s)", chat)
        yield encode_sse(ErrorEvent(code="no_result", detail=_STUCK, conversation_id=chat))
    except Exception as exc:
        _logger.exception("The agent failed (conversation=%s)", chat)
        if isinstance(exc, ProviderBusyError):
            yield encode_sse(_failure_event(exc, chat))
        else:
            yield encode_sse(ErrorEvent(detail=_BROKEN, conversation_id=chat))
    finally:
        close = getattr(provider, "aclose", None)
        if callable(close):
            await close()


async def _save(
    conn: AsyncConnection,
    chat_id: uuid.UUID,
    result: AgentResult,
    done: list[Activity],
    spent: Usage,
    state: AgentState[Any] | None,
) -> list[str]:
    """Save the result with the chat and return the events that show it."""
    chat = str(chat_id)
    plan = result.plan.model_dump(mode="json") if result.plan else None
    text = plan_text(result.plan) if result.plan else result.text
    message_id = await _save_answer(
        conn,
        chat_id,
        text,
        abstained=result.abstained,
        cache_hit=False,
        input_tokens=spent.input_tokens,
        output_tokens=spent.output_tokens,
        cost=spent.cost_usd,
        cited_chunks=result.cited,
        details={
            "plan": plan,
            "activity": [asdict(a) for a in done],
            "feedback": [asdict(f) for f in state.feedback] if state else [],
        },
    )
    rows = await conn.execute(
        sa.select(t_tools.c.id, t_tools.c.name).where(
            t_tools.c.id.in_({c.tool_id for c in result.cited})
        )
    )
    names = {row.id: str(row.name) for row in rows}
    events = []
    if result.cited:
        items = [
            SourceItem(
                label=n,
                tool=names.get(c.tool_id, ""),
                title=c.title or "",
                path=c.path,
                doc_date=str(c.doc_date) if c.doc_date else None,
                url=c.url,
            )
            for n, c in enumerate(result.cited, start=1)
        ]
        events.append(encode_sse(SourcesEvent(items=items, conversation_id=chat)))
        events += [
            encode_sse(
                CitationEvent(
                    label=item.label,
                    chunk_id=str(c.chunk_id),
                    tool=item.tool,
                    title=item.title,
                    path=item.path,
                    heading_path=c.heading_path,
                    doc_date=item.doc_date,
                    url=item.url,
                    conversation_id=chat,
                )
            )
            for item, c in zip(items, result.cited, strict=True)
        ]
    if plan is not None:
        events.append(encode_sse(PlanEvent(plan=plan, conversation_id=chat)))
    events.append(encode_sse(TokenEvent(text=text, conversation_id=chat)))
    events.append(
        encode_sse(
            DoneEvent(
                conversation_id=chat,
                message_id=str(message_id),
                input_tokens=spent.input_tokens,
                output_tokens=spent.output_tokens,
                cost_usd=float(spent.cost_usd),
                abstained=result.abstained,
            )
        )
    )
    return events
