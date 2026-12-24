"""Answer generation pipeline (R1.12, ARCHITECTURE §8.1).

Ten-step pipeline:
  1-2  Emit status:searching
  3    Cache lookup → hit: stream cached, done
  4    Retrieve chunks; emit sources
  5    Abstain if top score < threshold
  6    Spend guard reserve
  7    Build LLM messages; emit status:answering
  8    Stream tokens; emit token + citation events as [n] markers appear
  9    Post-check: strip unknown markers; detect abstain
  10   Persist messages + citations; write cache; emit done
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.embeddings.fastembed_local import FastEmbedLocal
from src.integrations.llm.base import LLMProvider as LLMProviderProtocol
from src.integrations.llm.base import Message, Usage
from src.integrations.llm.ollama_adapter import OllamaAdapter
from src.integrations.llm.pricing import cost_usd
from src.modules.assistant.cache import build_cache_key, cache_lookup, cache_write
from src.modules.assistant.citations import (
    detect_abstain,
    parse_citation_labels,
    strip_unknown_citations,
)
from src.modules.assistant.events import (
    AbstainEvent,
    CapReachedEvent,
    CitationEvent,
    DoneEvent,
    ErrorEvent,
    SourceItem,
    SourcesEvent,
    StatusEvent,
    TokenEvent,
    encode_sse,
)
from src.modules.platform.settings import LLMProvider, OneStopSettings, get_onestop_settings
from src.modules.platform.spend import CapExceededError, PersistedSpendGuard
from src.modules.platform.tables import (
    t_citations,
    t_conversations,
    t_messages,
    t_spaces,
    t_tools,
)
from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search
from src.modules.retrieval.ranking import RankingWeights, ScoredChunk, rank_chunks

__all__ = ["answer_stream"]

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ABSTAIN_THRESHOLD: float = 0.005
MAX_CONTEXT_CHUNKS: int = 8
MAX_HISTORY_TURNS: int = 3
MAX_OUTPUT_TOKENS: int = 600
TEMPERATURE: float = 0.2

_PROMPTS_DIR = Path(__file__).parent / "prompts"

# Module-level embedder; lazily initialised on first request.
_embedder: FastEmbedLocal | None = None


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _load_prompt(name: str) -> str:
    """Read a versioned prompt file from the prompts directory.

    Args:
        name: Filename relative to the ``prompts/`` directory.

    Returns:
        The file contents as a string.

    Raises:
        FileNotFoundError: If the prompt file does not exist.
    """
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8")


def _get_embedder(settings: OneStopSettings) -> FastEmbedLocal:
    """Return the process-level embedder, initialising it on first call.

    Uses a module-level singleton to avoid reloading model weights per request.

    Args:
        settings: Application settings (provides the embedding model name).

    Returns:
        A ready-to-use :class:`FastEmbedLocal` instance.
    """
    global _embedder  # noqa: PLW0603
    if _embedder is None:
        _embedder = FastEmbedLocal(model=settings.embedding_model)
    return _embedder


async def _get_internal_space_id(conn: AsyncConnection) -> uuid.UUID:
    """Look up the UUID of the ``internal`` space.

    Args:
        conn: Active async database connection.

    Returns:
        UUID of the internal space.

    Raises:
        ValueError: If no space with ``slug='internal'`` exists.
    """
    result = await conn.execute(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    row = result.scalar_one_or_none()
    if row is None:
        msg = "No space with slug='internal' found."
        raise ValueError(msg)
    return uuid.UUID(str(row))  # type: ignore[unreachable]


async def _get_or_create_conversation(
    conn: AsyncConnection,
    conversation_id: uuid.UUID | None,
    user_id: uuid.UUID,
    space_id: uuid.UUID,
) -> uuid.UUID:
    """Return an existing conversation UUID or create a new one.

    If *conversation_id* is provided and belongs to *user_id*, the same UUID
    is returned.  Otherwise a new conversation row is inserted.

    Args:
        conn: Active async database connection.
        conversation_id: Existing conversation UUID from the client, or None.
        user_id: UUID of the authenticated user.
        space_id: UUID of the knowledge space.

    Returns:
        UUID of the resolved or newly created conversation.
    """
    if conversation_id is not None:
        result = await conn.execute(
            sa.select(t_conversations.c.id).where(
                t_conversations.c.id == conversation_id,
                t_conversations.c.user_id == user_id,
            )
        )
        row = result.scalar_one_or_none()
        if row is not None:
            return uuid.UUID(str(row))  # type: ignore[unreachable]

    new_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_conversations).values(
            id=new_id,
            space_id=space_id,
            user_id=user_id,
            channel="web",
        )
    )
    return new_id


async def _load_history(conn: AsyncConnection, conversation_id: uuid.UUID) -> list[Message]:
    """Load the last ``MAX_HISTORY_TURNS`` messages for the conversation.

    Fetches in DESC order (newest first), then reverses to chronological order
    for the LLM message list.

    Args:
        conn: Active async database connection.
        conversation_id: UUID of the conversation to load history for.

    Returns:
        List of :class:`Message` objects in chronological order.
    """
    result = await conn.execute(
        sa.select(t_messages.c.role, t_messages.c.content)
        .where(
            t_messages.c.conversation_id == conversation_id,
            t_messages.c.content.is_not(None),
        )
        .order_by(t_messages.c.created_at.desc())
        .limit(MAX_HISTORY_TURNS * 2)
    )
    rows = result.mappings().fetchall()
    return [
        Message(role=str(row["role"]), content=str(row["content"]))  # type: ignore[arg-type]
        for row in reversed(rows)
        if row["content"] is not None
    ]


async def _load_tool_names(
    conn: AsyncConnection,
    tool_ids: list[uuid.UUID],
) -> dict[uuid.UUID, str]:
    """Return a mapping of tool UUID → tool name.

    Args:
        conn: Active async database connection.
        tool_ids: List of tool UUIDs to look up.

    Returns:
        Dictionary mapping each UUID to its ``name`` column value.
    """
    if not tool_ids:
        return {}
    result = await conn.execute(
        sa.select(t_tools.c.id, t_tools.c.name).where(t_tools.c.id.in_(tool_ids))
    )
    return {uuid.UUID(str(row.id)): str(row.name) for row in result}


def _build_doc_user_message(
    chunks: list[ScoredChunk],
    tool_names: dict[uuid.UUID, str],
    question: str,
) -> str:
    """Build the user message containing doc blocks and the question.

    Each chunk is wrapped in a ``<doc id="n" ...>`` tag.  The question
    follows in a ``<question>`` tag.

    Args:
        chunks: Scored and ranked context chunks.
        tool_names: Mapping of tool UUID → display name.
        question: The user's original question.

    Returns:
        The formatted user message string.
    """
    parts: list[str] = []
    for i, chunk in enumerate(chunks, start=1):
        tool_name = tool_names.get(chunk.tool_id, str(chunk.tool_id))
        date_attr = f' date="{chunk.doc_date}"' if chunk.doc_date is not None else ""
        section = " > ".join(chunk.heading_path) if chunk.heading_path else ""
        parts.append(
            f'<doc id="{i}" tool="{tool_name}" path="{chunk.path}"'
            f' section="{section}"{date_attr}>\n{chunk.text}\n</doc>'
        )
    parts.append(f"<question>{question}</question>")
    return "\n\n".join(parts)


def _build_provider(settings: OneStopSettings) -> LLMProviderProtocol:
    """Return the configured LLM provider adapter (Ollama, Anthropic, or Gemini)."""
    from src.core.errors import ConfigurationError  # noqa: PLC0415
    from src.integrations.llm.anthropic_adapter import AnthropicAdapter  # noqa: PLC0415
    from src.integrations.llm.gemini_adapter import GeminiAdapter  # noqa: PLC0415

    if settings.llm_provider == LLMProvider.OLLAMA:
        model = settings.llm_model or "llama3.2"
        return OllamaAdapter(model=model, base_url=settings.ollama_base_url)
    # No default for paid providers: models are retired and prices differ.
    paid_model = settings.llm_model
    if not paid_model:
        raise ConfigurationError(f"LLM_MODEL is required for LLM_PROVIDER={settings.llm_provider}")
    if settings.llm_provider == LLMProvider.ANTHROPIC:
        if settings.anthropic_api_key is None:
            raise ConfigurationError("ANTHROPIC_API_KEY is required for LLM_PROVIDER=anthropic")
        return AnthropicAdapter(
            api_key=settings.anthropic_api_key.get_secret_value(),
            model=paid_model,
        )
    if settings.llm_provider == LLMProvider.GEMINI:
        if settings.gemini_api_key is None:
            raise ConfigurationError("GEMINI_API_KEY is required for LLM_PROVIDER=gemini")
        return GeminiAdapter(
            api_key=settings.gemini_api_key.get_secret_value(),
            model=paid_model,
        )
    msg = f"LLM provider {settings.llm_provider!r} is not yet supported."  # type: ignore[unreachable]
    raise NotImplementedError(msg)


async def _persist_turn(
    conn: AsyncConnection,
    conversation_id: uuid.UUID,
    user_content: str,
    assistant_content: str,
    *,
    abstained: bool,
    cache_hit: bool,
    input_tokens: int,
    output_tokens: int,
    cost: Decimal,
    cited_chunks: list[ScoredChunk],
) -> uuid.UUID:
    """Persist both messages for a turn and their citations.

    Inserts a user message row, an assistant message row, one citation row per
    cited chunk, and updates ``conversations.last_message_at``.

    Args:
        conn: Active async database connection.
        conversation_id: UUID of the conversation this turn belongs to.
        user_content: The user's raw question text.
        assistant_content: The final (post-checked) assistant reply.
        abstained: Whether the assistant returned a 'cannot answer' response.
        cache_hit: Whether the answer was served from cache.
        input_tokens: Prompt tokens consumed.
        output_tokens: Completion tokens generated.
        cost: Actual cost in USD.
        cited_chunks: Chunks cited in the response (for citation rows).

    Returns:
        UUID of the newly inserted assistant message row.
    """
    user_msg_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_messages).values(
            id=user_msg_id,
            conversation_id=conversation_id,
            role="user",
            content=user_content,
            abstained=False,
            cache_hit=False,
            input_tokens=None,
            output_tokens=None,
            cost_usd=None,
        )
    )

    assistant_msg_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_messages).values(
            id=assistant_msg_id,
            conversation_id=conversation_id,
            role="assistant",
            content=assistant_content,
            abstained=abstained,
            cache_hit=cache_hit,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
        )
    )

    for idx, chunk in enumerate(cited_chunks, start=1):
        await conn.execute(
            sa.insert(t_citations).values(
                message_id=assistant_msg_id,
                chunk_id=chunk.chunk_id,
                citation_index=idx,
            )
        )

    await conn.execute(
        sa.update(t_conversations)
        .where(t_conversations.c.id == conversation_id)
        .values(last_message_at=sa.text("now()"))
    )

    return assistant_msg_id


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


async def answer_stream(
    conn: AsyncConnection,
    message: str,
    conversation_id_in: uuid.UUID | None,
    scope_tool_id: uuid.UUID | None,
    user_id: uuid.UUID,
    space_id: uuid.UUID | None = None,
    *,
    settings: OneStopSettings | None = None,
) -> AsyncGenerator[str, None]:
    r"""Stream SSE-encoded events for one answer-pipeline request.

    The generator yields raw SSE strings (``data: {json}\n\n``) that the
    FastAPI route forwards directly to the client.

    Pipeline steps:
        1. Emit ``status:searching``.
        2. Resolve ``space_id`` if not provided.
        3. Cache lookup — on hit, stream the cached answer and exit.
        4. Embed query, run hybrid search, rank chunks, emit ``SourcesEvent``.
        5. Abstain if no chunks or top score < ``ABSTAIN_THRESHOLD``.
        6. Reserve spend.
        7. Build messages, emit ``status:answering``.
        8. Stream tokens; detect and emit ``CitationEvent`` per ``[n]`` marker.
        9. Post-check: strip unknown citations, detect abstain in final text.
        10. Persist turn and citations; write cache; emit ``DoneEvent``.

    Args:
        conn: Open ``AsyncConnection`` inside an active transaction.
        message: The user's question.
        conversation_id_in: Existing conversation UUID from the client, or None.
        scope_tool_id: Optional tool UUID to boost in ranking.
        user_id: UUID of the authenticated user.
        space_id: UUID of the knowledge space; ``None`` → look up ``internal``.
        settings: Application settings; defaults to the process singleton.

    Yields:
        SSE-encoded event strings.
    """
    if settings is None:
        settings = get_onestop_settings()

    conversation_id_str = ""

    # Step 1: emit searching status
    yield encode_sse(StatusEvent(state="searching", conversation_id=""))

    try:
        # Step 2: resolve space_id
        if space_id is None:
            space_id = await _get_internal_space_id(conn)

        # Get or create conversation
        conversation_uuid = await _get_or_create_conversation(
            conn, conversation_id_in, user_id, space_id
        )
        conversation_id_str = str(conversation_uuid)

        # Step 3: cache lookup
        cache_key = build_cache_key(space_id, message, scope_tool_id)
        cached = await cache_lookup(conn, cache_key)
        if cached is not None:
            yield encode_sse(TokenEvent(text=cached, conversation_id=conversation_id_str))
            assistant_msg_id = await _persist_turn(
                conn,
                conversation_uuid,
                message,
                cached,
                abstained=False,
                cache_hit=True,
                input_tokens=0,
                output_tokens=0,
                cost=Decimal("0"),
                cited_chunks=[],
            )
            yield encode_sse(
                DoneEvent(
                    conversation_id=conversation_id_str,
                    message_id=str(assistant_msg_id),
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    abstained=False,
                    cache_hit=True,
                )
            )
            return

        # Step 4: embed query, retrieve, rank
        embedder = _get_embedder(settings)
        vectors = embedder.embed([message])
        query_vector = vectors[0]

        matches = await hybrid_search(
            conn,
            RetrievalParams(
                space_id=space_id,
                query=message,
                query_vector=query_vector,
                tool_id=scope_tool_id,
                include_catalog=True,
                can_see_restricted=False,
            ),
        )

        context_chunks = rank_chunks(
            matches,
            RankingWeights(),
            scope_tool_id=scope_tool_id,
            top_k=MAX_CONTEXT_CHUNKS,
        )

        tool_ids = list({c.tool_id for c in context_chunks})
        tool_names = await _load_tool_names(conn, tool_ids)

        source_items: list[SourceItem] = [
            SourceItem(
                label=i,
                tool=tool_names.get(c.tool_id, str(c.tool_id)),
                title=c.title or "",
                path=c.path,
                doc_date=str(c.doc_date) if c.doc_date is not None else None,
            )
            for i, c in enumerate(context_chunks, start=1)
        ]
        yield encode_sse(SourcesEvent(items=source_items, conversation_id=conversation_id_str))

        # Step 5: abstain if no relevant results
        if not context_chunks or context_chunks[0].score < ABSTAIN_THRESHOLD:
            abstain_text = "I couldn't find this in the documentation."
            assistant_msg_id = await _persist_turn(
                conn,
                conversation_uuid,
                message,
                abstain_text,
                abstained=True,
                cache_hit=False,
                input_tokens=0,
                output_tokens=0,
                cost=Decimal("0"),
                cited_chunks=[],
            )
            yield encode_sse(
                AbstainEvent(
                    reason="no_relevant_sources",
                    conversation_id=conversation_id_str,
                )
            )
            yield encode_sse(
                DoneEvent(
                    conversation_id=conversation_id_str,
                    message_id=str(assistant_msg_id),
                    abstained=True,
                )
            )
            return

        # Step 6: reserve spend
        provider = _build_provider(settings)
        guard = PersistedSpendGuard.from_settings(settings)

        system_prompt = _load_prompt("answer_v1.md")
        persona_prompt = _load_prompt("persona_web_v1.md")
        history = await _load_history(conn, conversation_uuid)
        doc_user_msg = _build_doc_user_message(context_chunks, tool_names, message)

        llm_messages: list[Message] = [
            Message(role="system", content=f"{persona_prompt}\n\n{system_prompt}"),
            *history,
            Message(role="user", content=doc_user_msg),
        ]

        cost_est = cost_usd(
            str(settings.llm_provider),
            settings.llm_model or "llama3.2",
            await provider.count_tokens(llm_messages),
            MAX_OUTPUT_TOKENS,
        )

        try:
            await guard.reserve(conn, cost_est)
        except CapExceededError as exc:
            scope_map = {
                "day_cap": "day",
                "month_cap": "month",
                "kill_switch": "kill_switch",
            }
            scope = scope_map.get(exc.reason, "day")
            yield encode_sse(CapReachedEvent(scope=scope, conversation_id=conversation_id_str))
            return

        # Step 7: emit answering status
        yield encode_sse(StatusEvent(state="answering", conversation_id=conversation_id_str))

        # Step 8: stream tokens, detect citations
        full_text = ""
        all_seen_labels: set[int] = set()
        emitted_labels: set[int] = set()
        usage = Usage(input_tokens=0, output_tokens=0, cost_usd=Decimal("0"))

        try:
            async for delta in provider.stream(
                llm_messages,
                max_tokens=MAX_OUTPUT_TOKENS,
                temperature=TEMPERATURE,
            ):
                full_text += delta.text
                yield encode_sse(TokenEvent(text=delta.text, conversation_id=conversation_id_str))

                # Detect newly completed [n] patterns
                new_labels = set(parse_citation_labels(full_text))
                for label in sorted(new_labels - emitted_labels):
                    all_seen_labels.add(label)
                    if 1 <= label <= len(context_chunks):
                        chunk = context_chunks[label - 1]
                        tool_name = tool_names.get(chunk.tool_id, str(chunk.tool_id))
                        yield encode_sse(
                            CitationEvent(
                                label=label,
                                chunk_id=str(chunk.chunk_id),
                                tool=tool_name,
                                title=chunk.title or "",
                                path=chunk.path,
                                heading_path=chunk.heading_path,
                                doc_date=str(chunk.doc_date) if chunk.doc_date else None,
                                conversation_id=conversation_id_str,
                            )
                        )
                    emitted_labels.add(label)

            usage = await provider.get_usage()

            await guard.record(
                conn,
                purpose="answer",
                provider=str(settings.llm_provider),
                model=settings.llm_model or "llama3.2",
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost=usage.cost_usd,
                conversation_id=conversation_uuid,
            )

        except Exception:
            _logger.exception("Error during LLM streaming for conversation %s", conversation_id_str)
            yield encode_sse(
                ErrorEvent(
                    code="internal_error",
                    detail="LLM streaming failed.",
                    conversation_id=conversation_id_str,
                )
            )
            return

        # Step 9: post-check
        valid_labels = {n for n in all_seen_labels if 1 <= n <= len(context_chunks)}
        final_text = strip_unknown_citations(full_text, valid_labels)
        abstained = detect_abstain(final_text)

        # Determine cited chunks for persistence
        cited_chunks = [context_chunks[n - 1] for n in sorted(valid_labels)]

        # Step 10: persist, maybe cache, emit done
        assistant_msg_id = await _persist_turn(
            conn,
            conversation_uuid,
            message,
            final_text,
            abstained=abstained,
            cache_hit=False,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost=usage.cost_usd,
            cited_chunks=cited_chunks,
        )

        if not abstained and valid_labels:
            await cache_write(
                conn,
                space_id,
                cache_key,
                final_text,
                [c.chunk_id for c in cited_chunks],
            )

        yield encode_sse(
            DoneEvent(
                conversation_id=conversation_id_str,
                message_id=str(assistant_msg_id),
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=float(usage.cost_usd),
                abstained=abstained,
                cache_hit=False,
            )
        )

    except Exception:
        _logger.exception(
            "Unexpected error in answer_stream (conversation=%s)", conversation_id_str
        )
        yield encode_sse(
            ErrorEvent(
                code="internal_error",
                detail="An unexpected error occurred.",
                conversation_id=conversation_id_str,
            )
        )
