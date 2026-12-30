"""Answer generation pipeline (R1.12, ARCHITECTURE §8.1), used with ``CHAT_MODE=workflow``.

Ten-step pipeline:
  1-2  Emit status:searching; save the question
  3    Cache lookup → hit: stream cached, done
  4    Retrieve chunks; emit sources
  5    Abstain if top score < threshold and the tool has no introduction
  6    Spend guard reserve
  7    Build LLM messages; emit status:answering
  8    Stream tokens; emit token + citation events as [n] markers appear
  9    Post-check: strip unknown markers; detect abstain
  10   Save answer + citations; write cache; emit done
"""

from __future__ import annotations

import asyncio
import html
import logging
import math
import re
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import ProviderBusyError
from src.integrations.embeddings.fastembed_local import FastEmbedLocal, get_embedder
from src.integrations.llm.base import LLMProvider as LLMProviderProtocol
from src.integrations.llm.base import Message, Usage
from src.integrations.llm.ollama_adapter import OllamaAdapter
from src.integrations.llm.pricing import cost_usd
from src.modules.assistant.cache import build_cache_key, cache_lookup, cache_write
from src.modules.assistant.citations import (
    LiveCitationFilter,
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
    t_chunks,
    t_citations,
    t_conversations,
    t_document_versions,
    t_documents,
    t_messages,
    t_spaces,
    t_tools,
)
from src.modules.retrieval.hybrid import (
    ChunkMatch,
    RetrievalParams,
    discussed_chunks,
    hybrid_search,
    introduction_chunks,
)
from src.modules.retrieval.ranking import (
    RankingWeights,
    ScoredChunk,
    add_discussed,
    add_introduction,
    doc_cap,
    merge_matches,
    rank_chunks,
)

__all__ = ["answer_stream", "answering", "build_provider", "is_answering"]

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ABSTAIN_THRESHOLD: float = 0.005
MIN_COSINE_SIMILARITY: float = 0.35
MAX_CONTEXT_CHUNKS: int = 8
INTRODUCTION_CHUNKS: int = 3
DISCUSSED_CHUNKS: int = 4
FOUND_TOOLS_INTRODUCED: int = 3
FOUND_TOOL_INTRODUCTION_CHUNKS: int = 2
MAX_HISTORY_TURNS: int = 3
MAX_OUTPUT_TOKENS: int = 600
TEMPERATURE: float = 0.2

_PROMPTS_DIR = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class _CachedChunk:
    """Source details re-loaded for an answer served from the cache."""

    label: int
    chunk_id: uuid.UUID
    tool: str
    title: str
    path: str
    heading_path: list[str]
    doc_date: str | None
    url: str | None


# Conversations whose answer is being written now.  Kept in memory: the app runs as
# one process, and after a restart no answer is being written.
_answering: set[uuid.UUID] = set()


@contextmanager
def answering(conversation_id: uuid.UUID) -> Iterator[None]:
    """Mark the conversation as being answered while the block runs."""
    _answering.add(conversation_id)
    try:
        yield
    finally:
        _answering.discard(conversation_id)


def is_answering(conversation_id: uuid.UUID) -> bool:
    """Return True while an answer for this conversation is being written."""
    return conversation_id in _answering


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
        _embedder = get_embedder(settings.embedding_model)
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
    *,
    host_tool_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """Return an existing conversation UUID or create a new one.

    If *conversation_id* is provided and belongs to *user_id*, the same UUID
    is returned.  Otherwise a new conversation row is inserted.

    Args:
        conn: Active async database connection.
        conversation_id: Existing conversation UUID from the client, or None.
        user_id: UUID of the authenticated user.
        space_id: UUID of the knowledge space.
        host_tool_id: Optional scoped tool UUID recorded on new conversations.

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
            host_tool_id=host_tool_id,
        )
    )
    return new_id


async def _load_history(conn: AsyncConnection, conversation_id: uuid.UUID) -> list[Message]:
    """Load the last ``MAX_HISTORY_TURNS`` answered questions of the conversation.

    Questions without an answer are left out: the one being asked now, and
    earlier ones that failed.

    Args:
        conn: Active async database connection.
        conversation_id: UUID of the conversation to load history for.

    Returns:
        List of :class:`Message` objects in chronological order.
    """
    limit = MAX_HISTORY_TURNS * 2
    result = await conn.execute(
        sa.select(t_messages.c.role, t_messages.c.content)
        .where(
            t_messages.c.conversation_id == conversation_id,
            t_messages.c.content.is_not(None),
        )
        .order_by(t_messages.c.created_at.desc())
        .limit(limit + 1)
    )
    history: list[Message] = []
    question: Message | None = None
    for row in reversed(result.mappings().fetchall()):
        if row["role"] == "user":
            question = Message(role="user", content=str(row["content"]))
        elif question is not None:
            history += [question, Message(role="assistant", content=str(row["content"]))]
            question = None
    return history[-limit:]


# Words that point back to something said before.
_POINTING = """
it its that this these those they them their one ones both either neither same other
others another former latter
"""
_POINTING_WORDS = frozenset(_POINTING.split())

# Words that mean nothing on their own.
_EMPTY = """
a an and are as at be best better but by can cheaper compare could difference do does
easier else example examples explain faster for from give good had has have help how i
if in is less like me more most my no not of ok okay on or please recommend say should
show simpler so some tell than thanks the then there to too us use using want was we
what when where which who why will with worse worst would yes you your
"""
_EMPTY_WORDS = frozenset(_EMPTY.split())


def _earlier_questions(history: list[Message]) -> list[str]:
    """Return the last two questions of the conversation."""
    return [m.content for m in history if m.role == "user"][-2:]


def _search_texts(message: str, history: list[Message]) -> list[str]:
    """Return the texts to search for: the question, and with the questions before it.

    "Which is better?" says nothing alone and would find any text with "better" in it,
    so such a question is searched only together with the last two questions.
    """
    earlier = _earlier_questions(history)
    if not earlier:
        return [message]
    together = "\n".join([*earlier, message])
    words = set(re.findall(r"\w+", message.lower()))
    if words & _POINTING_WORDS or words <= _EMPTY_WORDS:
        return [together]
    return [message, together]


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


def _failure_event(exc: Exception, conversation_id: str) -> ErrorEvent:
    """Tell the user to wait when the AI provider is busy, else report a failure."""
    if not isinstance(exc, ProviderBusyError):
        return ErrorEvent(detail="LLM streaming failed.", conversation_id=conversation_id)
    wait = exc.retry_after_s
    if wait is None:
        when = "in a minute"
    elif wait <= 90:
        when = f"in about {max(2, math.ceil(wait))} seconds"
    else:
        when = f"in about {math.ceil(wait / 60)} minutes"
    return ErrorEvent(
        code="provider_busy",
        detail=f"The AI model is busy right now. Please try again {when}.",
        conversation_id=conversation_id,
    )


_PROMPT_TAG_RE = re.compile(r"<(?=\s*/?\s*(?:doc|question)\b)", re.IGNORECASE)


def _neutralise_prompt_tags(text: str) -> str:
    """Escape only the tags that delimit the prompt, leaving other markup readable.

    Escaping every ``<`` would turn code samples into ``&lt;`` for the model.
    """
    return _PROMPT_TAG_RE.sub("&lt;", text)


async def _load_cached_context(
    conn: AsyncConnection, chunk_ids: list[uuid.UUID]
) -> list[_CachedChunk]:
    """Load source details for a cached answer, in ``[n]`` label order."""
    if not chunk_ids:
        return []
    result = await conn.execute(
        sa.select(
            t_chunks.c.id,
            t_chunks.c.heading_path,
            t_chunks.c.doc_date,
            t_tools.c.name,
            t_documents.c.title,
            t_documents.c.path,
            t_documents.c.url,
        )
        .join(t_document_versions, t_document_versions.c.id == t_chunks.c.document_version_id)
        .join(t_documents, t_documents.c.id == t_document_versions.c.document_id)
        .join(t_tools, t_tools.c.id == t_chunks.c.tool_id)
        .where(t_chunks.c.id.in_(chunk_ids))
    )
    rows = {uuid.UUID(str(row["id"])): row for row in result.mappings().fetchall()}
    return [
        _CachedChunk(
            label=label,
            chunk_id=cid,
            tool=str(rows[cid]["name"]),
            title=str(rows[cid]["title"] or ""),
            path=str(rows[cid]["path"]),
            heading_path=list(rows[cid]["heading_path"] or []),
            doc_date=str(rows[cid]["doc_date"]) if rows[cid]["doc_date"] else None,
            url=rows[cid]["url"],
        )
        for label, cid in enumerate(chunk_ids, start=1)
        if cid in rows
    ]


def _build_doc_user_message(
    chunks: list[ScoredChunk],
    tool_names: dict[uuid.UUID, str],
    question: str,
    earlier: Sequence[str] = (),
) -> str:
    """Build the user message containing doc blocks and the question.

    Each chunk is wrapped in a ``<doc id="n" ...>`` tag.  The question
    follows in a ``<question>`` tag.

    Args:
        chunks: Scored and ranked context chunks.
        tool_names: Mapping of tool UUID → display name.
        question: The user's original question.
        earlier: The questions before it, when it means little without them.

    Returns:
        The formatted user message string.
    """
    parts: list[str] = []
    for i, chunk in enumerate(chunks, start=1):
        tool_name = html.escape(tool_names.get(chunk.tool_id, str(chunk.tool_id)), quote=True)
        path_attr = html.escape(chunk.path, quote=True)
        date_attr = (
            f' date="{html.escape(str(chunk.doc_date), quote=True)}"'
            if chunk.doc_date is not None
            else ""
        )
        section = html.escape(
            " > ".join(chunk.heading_path) if chunk.heading_path else "", quote=True
        )
        # Neutralise only our own delimiters so untrusted text cannot break out of
        # <doc>/<question> while code samples stay readable for the model.
        safe_text = _neutralise_prompt_tags(chunk.text)
        parts.append(
            f'<doc id="{i}" tool="{tool_name}" path="{path_attr}"'
            f' section="{section}"{date_attr}>\n{safe_text}\n</doc>'
        )
    if earlier:
        asked = "\n".join(f"- {_neutralise_prompt_tags(text)}" for text in earlier)
        parts.append(
            "The question below continues the conversation. Answer it for the tools and"
            f" topics of the questions before it:\n{asked}\n"
            "If it compares tools, the answer is what the docs say about each of them."
        )
    names = list(dict.fromkeys(tool_names.get(c.tool_id, str(c.tool_id)) for c in chunks))
    if len(names) > 1:
        listed = ", ".join(_neutralise_prompt_tags(name) for name in names)
        parts.append(
            f"The docs come from {len(names)} tools: {listed}. If the question asks which tool"
            " to use, check the docs of each one and name every tool that fits."
        )
    safe_question = _neutralise_prompt_tags(question)
    parts.append(f"<question>{safe_question}</question>")
    return "\n\n".join(parts)


def build_provider(settings: OneStopSettings) -> LLMProviderProtocol:
    """Return the configured LLM provider adapter (Ollama, Anthropic, Gemini or Groq)."""
    from src.core.errors import ConfigurationError  # noqa: PLC0415
    from src.integrations.llm.anthropic_adapter import AnthropicAdapter  # noqa: PLC0415
    from src.integrations.llm.gemini_adapter import GeminiAdapter  # noqa: PLC0415
    from src.integrations.llm.groq_adapter import GroqAdapter  # noqa: PLC0415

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
    if settings.llm_provider == LLMProvider.GROQ:
        if settings.groq_api_key is None:
            raise ConfigurationError("GROQ_API_KEY is required for LLM_PROVIDER=groq")
        return GroqAdapter(
            api_key=settings.groq_api_key.get_secret_value(),
            model=paid_model,
        )
    msg = f"LLM provider {settings.llm_provider!r} is not yet supported."  # type: ignore[unreachable]
    raise NotImplementedError(msg)


async def _save_question(conn: AsyncConnection, conversation_id: uuid.UUID, text: str) -> None:
    """Save the question before the answer is written, so it is never lost.

    Asking the same question again after a failure continues with the saved one.
    """
    last = await conn.execute(
        sa.select(t_messages.c.role, t_messages.c.content)
        .where(t_messages.c.conversation_id == conversation_id)
        .order_by(t_messages.c.created_at.desc())
        .limit(1)
    )
    row = last.mappings().fetchone()
    if row is None or row["role"] != "user" or row["content"] != text:
        await conn.execute(
            sa.insert(t_messages).values(
                conversation_id=conversation_id,
                role="user",
                content=text,
                created_at=sa.text("clock_timestamp()"),
            )
        )
    await _touch_conversation(conn, conversation_id)


async def _touch_conversation(conn: AsyncConnection, conversation_id: uuid.UUID) -> None:
    """Move the conversation to the top of the user's list."""
    await conn.execute(
        sa.update(t_conversations)
        .where(t_conversations.c.id == conversation_id)
        .values(last_message_at=sa.text("now()"))
    )


async def _save_answer(
    conn: AsyncConnection,
    conversation_id: uuid.UUID,
    content: str,
    *,
    abstained: bool,
    cache_hit: bool,
    input_tokens: int,
    output_tokens: int,
    cost: Decimal,
    cited_chunks: Sequence[ScoredChunk | ChunkMatch | _CachedChunk],
    cited_labels: list[int] | None = None,
    details: dict[str, Any] | None = None,
) -> uuid.UUID:
    """Save the answer and one citation row per cited chunk, with its ``[n]`` label."""
    assistant_msg_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_messages).values(
            id=assistant_msg_id,
            conversation_id=conversation_id,
            role="assistant",
            content=content,
            abstained=abstained,
            cache_hit=cache_hit,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            details=details,
            created_at=sa.text("clock_timestamp()"),
        )
    )

    labels = (
        cited_labels
        if cited_labels is not None and len(cited_labels) == len(cited_chunks)
        else list(range(1, len(cited_chunks) + 1))
    )
    for label, chunk in zip(labels, cited_chunks, strict=True):
        await conn.execute(
            sa.insert(t_citations).values(
                message_id=assistant_msg_id,
                chunk_id=chunk.chunk_id,
                citation_index=label,
            )
        )

    await _touch_conversation(conn, conversation_id)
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
    session_id: uuid.UUID | None = None,
    is_admin: bool = False,
    reopen: Callable[[], Awaitable[AsyncConnection]] | None = None,
) -> AsyncGenerator[str, None]:
    r"""Stream SSE-encoded events for one answer-pipeline request.

    The generator yields raw SSE strings (``data: {json}\n\n``) that the
    FastAPI route forwards directly to the client.

    Pipeline steps:
        1. Emit ``status:searching``.
        2. Resolve ``space_id`` if not provided; save the question.
        3. Cache lookup — on hit, stream the cached answer and exit.
        4. Embed query, run hybrid search, rank chunks, emit ``SourcesEvent``.  A
           follow-up is searched together with the questions before it, and gets the
           chunks that the last answers cited.
        5. Abstain if no chunks score ``ABSTAIN_THRESHOLD`` and the tool has no
           introduction (1stop.md or README).
        6. Reserve spend.
        7. Build messages, emit ``status:answering``.
        8. Stream tokens; detect and emit ``CitationEvent`` per ``[n]`` marker.
        9. Post-check: strip unknown citations, detect abstain in final text.
        10. Save the answer and citations; write cache; emit ``DoneEvent``.

    Args:
        conn: Open ``AsyncConnection`` inside an active transaction.
        message: The user's question.
        conversation_id_in: Existing conversation UUID from the client, or None.
        scope_tool_id: Optional tool UUID; only its documents are searched.
        user_id: UUID of the authenticated user.
        space_id: UUID of the knowledge space; ``None`` → look up ``internal``.
        settings: Application settings; defaults to the process singleton.
        session_id: Optional authenticated session UUID for spend attribution.
        is_admin: Whether the caller may retrieve restricted documents.
        reopen: Opens a new database connection.  When given, the turn is
            committed in short steps and *conn* is closed while the model
            writes, so a waiting chat holds neither the spend lock nor a
            pooled connection.  Without it everything runs on *conn* and the
            caller commits.

    Yields:
        SSE-encoded event strings.
    """
    if settings is None:
        settings = get_onestop_settings()

    conversation_id_str = ""
    conversation_uuid: uuid.UUID | None = None

    # Step 1: emit searching status
    yield encode_sse(StatusEvent(state="searching", conversation_id=""))

    try:
        # Step 2: resolve space_id
        if space_id is None:
            space_id = await _get_internal_space_id(conn)

        # Get or create conversation
        conversation_uuid = await _get_or_create_conversation(
            conn,
            conversation_id_in,
            user_id,
            space_id,
            host_tool_id=scope_tool_id,
        )
        conversation_id_str = str(conversation_uuid)
        _answering.add(conversation_uuid)
        await _save_question(conn, conversation_uuid, message)
        if reopen is not None:
            await conn.commit()
        # Tells the browser the conversation, so it can list a new chat at once.
        yield encode_sse(StatusEvent(state="searching", conversation_id=conversation_id_str))

        # Step 3: cache lookup (skip global cache on follow-up turns in an existing conversation)
        cache_key = build_cache_key(space_id, message, scope_tool_id)
        use_cache = conversation_id_in is None
        cached = await cache_lookup(conn, cache_key) if use_cache else None
        if cached is not None:
            cached_context = await _load_cached_context(conn, cached.chunk_ids)
            yield encode_sse(
                SourcesEvent(
                    items=[
                        SourceItem(
                            label=c.label,
                            tool=c.tool,
                            title=c.title,
                            path=c.path,
                            doc_date=c.doc_date,
                            url=c.url,
                        )
                        for c in cached_context
                    ],
                    conversation_id=conversation_id_str,
                )
            )
            yield encode_sse(TokenEvent(text=cached.answer, conversation_id=conversation_id_str))
            cited_in_answer = set(parse_citation_labels(cached.answer))
            cited_cached = [c for c in cached_context if c.label in cited_in_answer]
            for c in cited_cached:
                yield encode_sse(
                    CitationEvent(
                        label=c.label,
                        chunk_id=str(c.chunk_id),
                        tool=c.tool,
                        title=c.title,
                        path=c.path,
                        heading_path=c.heading_path,
                        doc_date=c.doc_date,
                        url=c.url,
                        conversation_id=conversation_id_str,
                    )
                )
            assistant_msg_id = await _save_answer(
                conn,
                conversation_uuid,
                cached.answer,
                abstained=False,
                cache_hit=True,
                input_tokens=0,
                output_tokens=0,
                cost=Decimal("0"),
                cited_chunks=cited_cached,
                cited_labels=[c.label for c in cited_cached],
            )
            if reopen is not None:
                await conn.commit()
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

        # Step 4: embed query off the event loop, retrieve, rank
        history = [] if conversation_id_in is None else await _load_history(conn, conversation_uuid)
        queries = _search_texts(message, history)
        embedder = _get_embedder(settings)
        vectors = await asyncio.to_thread(embedder.embed, queries)

        matches = merge_matches(
            *[
                await hybrid_search(
                    conn,
                    RetrievalParams(
                        space_id=space_id,
                        query=query,
                        query_vector=vector,
                        tool_id=scope_tool_id,
                        # A chosen tool is a promise: never answer from another tool.
                        include_catalog=scope_tool_id is None,
                        can_see_restricted=is_admin,
                        min_cosine_similarity=MIN_COSINE_SIMILARITY,
                    ),
                )
                for query, vector in zip(queries, vectors, strict=True)
            ]
        )

        context_chunks = rank_chunks(
            matches,
            RankingWeights(),
            scope_tool_id=scope_tool_id,
            per_doc_cap=doc_cap(matches, scope_tool_id, MAX_CONTEXT_CHUNKS),
            top_k=MAX_CONTEXT_CHUNKS,
        )
        if context_chunks and context_chunks[0].score < ABSTAIN_THRESHOLD:
            context_chunks = []
        if history:
            discussed = await discussed_chunks(
                conn,
                conversation_uuid,
                tool_id=scope_tool_id,
                can_see_restricted=is_admin,
                limit=DISCUSSED_CHUNKS,
            )
            context_chunks = add_discussed(context_chunks, discussed, MAX_CONTEXT_CHUNKS)
        if scope_tool_id is not None:
            # The introduction can answer "what is this tool" when the search finds nothing.
            introduction = await introduction_chunks(
                conn, scope_tool_id, can_see_restricted=is_admin, limit=INTRODUCTION_CHUNKS
            )
            context_chunks = add_introduction(context_chunks, introduction)
        else:
            # A found section can be a technical detail.  The introduction says what the
            # tool is for, so "which tool can help" sees every tool that was found.
            for found_tool in list(dict.fromkeys(c.tool_id for c in context_chunks))[
                :FOUND_TOOLS_INTRODUCED
            ]:
                introduction = await introduction_chunks(
                    conn,
                    found_tool,
                    can_see_restricted=is_admin,
                    limit=FOUND_TOOL_INTRODUCTION_CHUNKS,
                )
                context_chunks = add_introduction(context_chunks, introduction)

        tool_ids = list({c.tool_id for c in context_chunks})
        tool_names = await _load_tool_names(conn, tool_ids)

        source_items: list[SourceItem] = [
            SourceItem(
                label=i,
                tool=tool_names.get(c.tool_id, str(c.tool_id)),
                title=c.title or "",
                path=c.path,
                doc_date=str(c.doc_date) if c.doc_date is not None else None,
                url=c.url,
            )
            for i, c in enumerate(context_chunks, start=1)
        ]
        yield encode_sse(SourcesEvent(items=source_items, conversation_id=conversation_id_str))

        # Step 5: abstain if no relevant results
        if not context_chunks:
            abstain_text = "I couldn't find this in the documentation."
            assistant_msg_id = await _save_answer(
                conn,
                conversation_uuid,
                abstain_text,
                abstained=True,
                cache_hit=False,
                input_tokens=0,
                output_tokens=0,
                cost=Decimal("0"),
                cited_chunks=[],
            )
            if reopen is not None:
                await conn.commit()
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

        # Step 6: reserve spend (and release advisory lock before streaming!)
        provider = build_provider(settings)
        try:
            guard = PersistedSpendGuard.from_settings(settings)

            system_prompt = _load_prompt("answer_v2.md")
            persona_prompt = _load_prompt("persona_web_v1.md")
            # Searched only together with the earlier questions: it needs them here too.
            needs_earlier = bool(history) and message not in queries
            doc_user_msg = _build_doc_user_message(
                context_chunks,
                tool_names,
                message,
                _earlier_questions(history) if needs_earlier else (),
            )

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
                # Record the worst-case cost before the lock is released, so parallel
                # questions see it and a closed browser tab still leaves the spend on
                # the books.  Settled to the real cost when the stream ends.
                call_id = await guard.record(
                    conn,
                    purpose="answer",
                    provider=str(settings.llm_provider),
                    model=settings.llm_model or "llama3.2",
                    input_tokens=0,
                    output_tokens=0,
                    cost=cost_est,
                    conversation_id=conversation_uuid,
                    session_id=session_id,
                )
            except CapExceededError as exc:
                if reopen is not None:
                    await conn.commit()
                scope_map = {
                    "day_cap": "day",
                    "month_cap": "month",
                    "kill_switch": "kill_switch",
                }
                scope = scope_map.get(exc.reason, "day")
                yield encode_sse(CapReachedEvent(scope=scope, conversation_id=conversation_id_str))
                yield encode_sse(
                    DoneEvent(
                        conversation_id=conversation_id_str,
                        message_id="",
                        abstained=False,
                        cache_hit=False,
                    )
                )
                return

            if reopen is not None:
                # The commit releases pg_advisory_xact_lock and the close returns
                # the connection to the pool before the multi-second LLM stream.
                await conn.commit()
                await conn.close()

            # Step 7: emit answering status
            yield encode_sse(StatusEvent(state="answering", conversation_id=conversation_id_str))

            # Step 8: stream tokens, detect citations
            full_text = ""
            all_seen_labels: set[int] = set()
            emitted_labels: set[int] = set()
            live_filter = LiveCitationFilter(set(range(1, len(context_chunks) + 1)))
            usage = Usage(input_tokens=0, output_tokens=0, cost_usd=Decimal("0"))

            try:
                async for delta in provider.stream(
                    llm_messages,
                    max_tokens=MAX_OUTPUT_TOKENS,
                    temperature=TEMPERATURE,
                ):
                    full_text += delta.text
                    if shown := live_filter.feed(delta.text):
                        yield encode_sse(
                            TokenEvent(text=shown, conversation_id=conversation_id_str)
                        )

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
                                    url=chunk.url,
                                    conversation_id=conversation_id_str,
                                )
                            )
                        emitted_labels.add(label)

                if shown := live_filter.flush():
                    yield encode_sse(TokenEvent(text=shown, conversation_id=conversation_id_str))
                usage = await provider.get_usage()

                if reopen is not None:
                    conn = await reopen()
                await guard.settle(
                    conn,
                    call_id,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cost=usage.cost_usd,
                )

            except Exception as exc:
                _logger.exception(
                    "Error during LLM streaming for conversation %s", conversation_id_str
                )
                try:
                    if reopen is not None and conn.closed:
                        conn = await reopen()
                    await guard.settle(
                        conn,
                        call_id,
                        input_tokens=0,
                        output_tokens=0,
                        cost=Decimal("0"),
                        status="error",
                        error=str(exc)[:500],
                    )
                    if reopen is not None:
                        await conn.commit()
                except Exception:
                    _logger.exception("Failed to record LLM failure row")
                yield encode_sse(_failure_event(exc, conversation_id_str))
                return

            # Step 9: post-check
            valid_labels = {n for n in all_seen_labels if 1 <= n <= len(context_chunks)}
            sorted_valid_labels = sorted(valid_labels)
            final_text = strip_unknown_citations(full_text, valid_labels)
            abstained = detect_abstain(final_text)

            # Preserve the actual [n] labels when storing citations.
            cited_chunks = [context_chunks[n - 1] for n in sorted_valid_labels]

            # Step 10: persist, maybe cache, emit done
            assistant_msg_id = await _save_answer(
                conn,
                conversation_uuid,
                final_text,
                abstained=abstained,
                cache_hit=False,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost=usage.cost_usd,
                cited_chunks=cited_chunks,
                cited_labels=sorted_valid_labels,
            )

            # The cache key does not record who asked, so an answer that saw any
            # restricted chunk (cited or not) must never be cached.
            has_restricted = any(c.restricted for c in context_chunks)
            if use_cache and not history and not abstained and valid_labels and not has_restricted:
                await cache_write(
                    conn,
                    space_id,
                    cache_key,
                    final_text,
                    [c.chunk_id for c in context_chunks],
                )

            if reopen is not None:
                await conn.commit()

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
        finally:
            if reopen is not None:
                await conn.close()
            aclose = getattr(provider, "aclose", None)
            if callable(aclose):
                await aclose()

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
    finally:
        if conversation_uuid is not None:
            _answering.discard(conversation_uuid)
