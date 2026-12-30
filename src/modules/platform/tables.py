"""SQLAlchemy Core Table objects for the ``onestop`` schema (ARCHITECTURE S4.2).

These objects are the Python representation of migrations 0001 and 0002's DDL.
They are used to build typed queries in application code; the database schema
itself is the source of truth (managed by Alembic).

Column types use standard SQLAlchemy equivalents where Postgres-specific types
add no Python-side behaviour:

- ``citext``                             -> ``sa.Text()``
- ``uuid[]``                             -> ``postgresql.ARRAY(postgresql.UUID(...))``
- ``interval``                           -> ``sa.Interval()``
- ``bigint GENERATED ALWAYS AS IDENTITY``-> ``sa.BigInteger()`` + ``autoincrement``
- ``jsonb``                              -> ``postgresql.JSONB()``
- ``vector(n)``                          -> ``Vector(n)`` (defined below)

Migration history:
- 0001: all platform tables (R0.1 – R0.8)
- 0007: message_details — adds ``details`` to ``messages``
- 0002: session_link — adds ``session_id`` FK to ``llm_calls`` (R0.9)
- 0003: knowledge tables (tools, documents, chunks, …) — R1
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

__all__ = [
    "Vector",
    "metadata",
    # R0 platform tables
    "t_spaces",
    "t_users",
    "t_login_codes",
    "t_sessions",
    "t_llm_calls",
    "t_jobs",
    "t_schedules",
    "t_rate_limits",
    "t_email_deliveries",
    "t_audit_log",
    "t_settings_kv",
    # R1 knowledge tables
    "t_tools",
    "t_sources",
    "t_documents",
    "t_document_versions",
    "t_chunks",
    "t_tool_cards",
    "t_handover_answers",
    "t_quarantine_items",
    "t_registry_snapshots",
    "t_conversations",
    "t_messages",
    "t_citations",
    "t_feedback",
    "t_feedback_digests",
    "t_answer_cache",
]


class Vector(sa.types.UserDefinedType[Any]):
    """pgvector column type; accepts a list of floats or its JSON text form.

    Values are sent as text and cast in SQL.  Without the cast Postgres rejects
    the insert: "column is of type vector but expression is of type varchar".
    """

    cache_ok = True

    def __init__(self, dim: int) -> None:
        """Store the number of dimensions."""
        self.dim = dim

    def get_col_spec(self, **_: Any) -> str:
        """Return the DDL type name."""
        return f"vector({self.dim})"

    def bind_processor(self, dialect: Dialect) -> Callable[[Any], str | None]:
        """Convert a list of floats to pgvector's text form."""
        _ = dialect

        def process(value: Any) -> str | None:
            if value is None or isinstance(value, str):
                return value
            return json.dumps([float(x) for x in value])

        return process

    def bind_expression(self, bindvalue: sa.BindParameter[Any]) -> sa.ColumnElement[Any]:
        """Cast the bound text to ``vector``."""
        return sa.cast(bindvalue, self)


# All platform tables live in the ``onestop`` schema.
metadata = sa.MetaData(schema="onestop")

# ---------------------------------------------------------------------------
# Spaces
# ---------------------------------------------------------------------------

t_spaces = sa.Table(
    "spaces",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("slug", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

t_users = sa.Table(
    "users",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    # citext in Postgres; Text in Python -- case matching is DB-side.
    sa.Column("email", sa.Text(), nullable=False),
    sa.Column("display_name", sa.Text()),
    sa.Column("role", sa.Text(), nullable=False, server_default=sa.text("'staff'")),
    sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("last_login_at", sa.DateTime(timezone=True)),
)

# ---------------------------------------------------------------------------
# Login codes (OTP)
# ---------------------------------------------------------------------------

t_login_codes = sa.Table(
    "login_codes",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("email", sa.Text(), nullable=False),
    sa.Column("code_hash", sa.Text(), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
    sa.Column("consumed_at", sa.DateTime(timezone=True)),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

t_sessions = sa.Table(
    "sessions",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("token_hash", sa.Text(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("user_agent", sa.Text()),
)

# ---------------------------------------------------------------------------
# LLM calls (spend ledger + trace, D-22, ADR 0005)
# ---------------------------------------------------------------------------

t_llm_calls = sa.Table(
    "llm_calls",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    # ``day`` is a GENERATED ALWAYS AS (created_at::date) STORED column in
    # Postgres; we declare it as a regular column here so Python can read it.
    sa.Column("day", sa.Date(), nullable=False),
    sa.Column("purpose", sa.Text(), nullable=False),
    sa.Column("provider", sa.Text(), nullable=False),
    sa.Column("model", sa.Text(), nullable=False),
    sa.Column("prompt_version", sa.Text()),
    sa.Column("input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column("output_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column(
        "cost_usd",
        sa.Numeric(precision=10, scale=6),
        nullable=False,
        server_default=sa.text("0"),
    ),
    sa.Column("latency_ms", sa.Integer()),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'ok'")),
    sa.Column("trace_id", sa.Text()),
    sa.Column("conversation_id", postgresql.UUID(as_uuid=True)),
    sa.Column("message_id", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "retrieved_chunk_ids",
        postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
    ),
    sa.Column("error", sa.Text()),
    # session_id added by migration 0002 (R0.9): nullable FK to sessions.
    sa.Column("session_id", postgresql.UUID(as_uuid=True)),
)

# ---------------------------------------------------------------------------
# Jobs (async work queue, ADR 0003)
# ---------------------------------------------------------------------------

t_jobs = sa.Table(
    "jobs",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column(
        "payload",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'queued'")),
    sa.Column(
        "run_after",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
    sa.Column("locked_by", sa.Text()),
    sa.Column("locked_at", sa.DateTime(timezone=True)),
    sa.Column("last_error", sa.Text()),
    sa.Column("idempotency_key", sa.Text()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
)

# ---------------------------------------------------------------------------
# Schedules (named recurring jobs, ADR 0003/0004)
# ---------------------------------------------------------------------------

t_schedules = sa.Table(
    "schedules",
    metadata,
    sa.Column("name", sa.Text(), primary_key=True),
    sa.Column("interval", sa.Interval(), nullable=False),
    sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_run_at", sa.DateTime(timezone=True)),
    sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
)

# ---------------------------------------------------------------------------
# Rate limits (fixed-window counters, R0.5)
# ---------------------------------------------------------------------------

t_rate_limits = sa.Table(
    "rate_limits",
    metadata,
    sa.Column("key", sa.Text(), nullable=False),
    sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
    sa.Column("count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    sa.PrimaryKeyConstraint("key", "window_start"),
)

# ---------------------------------------------------------------------------
# Email deliveries (idempotent send records, R0.8)
# ---------------------------------------------------------------------------

t_email_deliveries = sa.Table(
    "email_deliveries",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("idempotency_key", sa.Text(), nullable=False),
    sa.Column("to_email", sa.Text(), nullable=False),
    sa.Column("template", sa.Text(), nullable=False),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
    sa.Column("sent_at", sa.DateTime(timezone=True)),
    sa.Column("error", sa.Text()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Audit log (append-only, bigint identity primary key, R0.5)
# ---------------------------------------------------------------------------

t_audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column(
        "id",
        sa.BigInteger(),
        primary_key=True,
        # GENERATED ALWAYS AS IDENTITY in Postgres.
        # We use autoincrement=True so SQLAlchemy knows it's DB-generated.
        autoincrement=True,
    ),
    sa.Column(
        "at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("actor_user_id", postgresql.UUID(as_uuid=True)),
    sa.Column("action", sa.Text(), nullable=False),
    sa.Column("target", sa.Text(), nullable=False),
    sa.Column(
        "detail",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
)

# ---------------------------------------------------------------------------
# Settings KV (runtime-editable values, R0.5)
# ---------------------------------------------------------------------------

t_settings_kv = sa.Table(
    "settings_kv",
    metadata,
    sa.Column("key", sa.Text(), primary_key=True),
    sa.Column(
        "value",
        postgresql.JSONB(),
        nullable=False,
    ),
    sa.Column("updated_by", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ===========================================================================
# R1 Knowledge tables (migration 0003)
# ===========================================================================

# ---------------------------------------------------------------------------
# Tools — one row per registered tool / skill / utility
# ---------------------------------------------------------------------------

t_tools = sa.Table(
    "tools",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("slug", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("summary", sa.Text()),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
    sa.Column(
        "is_stable",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column("author_name", sa.Text()),
    sa.Column("author_email", sa.Text()),
    sa.Column("maintainer_email", sa.Text()),
    sa.Column("registry_row_key", sa.Text()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Sources — pointers to GitHub repos, Drive files, and the registry
# ---------------------------------------------------------------------------

t_sources = sa.Table(
    "sources",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("tool_id", postgresql.UUID(as_uuid=True)),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column(
        "locator",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column("onestop_yaml", postgresql.JSONB()),
    sa.Column("last_revision", sa.Text()),
    sa.Column("last_synced_at", sa.DateTime(timezone=True)),
    sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'active'")),
    sa.Column("status_detail", sa.Text()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Documents — one row per file tracked across revisions
# ---------------------------------------------------------------------------

t_documents = sa.Table(
    "documents",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("path", sa.Text(), nullable=False),
    sa.Column("title", sa.Text()),
    sa.Column("url", sa.Text()),
    sa.Column("source_hash", sa.Text()),
    sa.Column("doc_type", sa.Text(), nullable=False),
    sa.Column("adr_status", sa.Text()),
    sa.Column(
        "authoritative",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "restricted",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column("doc_date", sa.Date()),
    # current_version_id is a DEFERRABLE FK to document_versions.id set by DDL
    sa.Column("current_version_id", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "is_deleted",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Document versions — one row per fetched revision
# ---------------------------------------------------------------------------

t_document_versions = sa.Table(
    "document_versions",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("revision", sa.Text(), nullable=False),
    sa.Column("content_hash", sa.Text(), nullable=False),
    sa.Column("raw_content", sa.Text(), nullable=False),
    sa.Column("byte_size", sa.Integer(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Chunks — text segments with vector + FTS + trigram support
# ---------------------------------------------------------------------------

t_chunks = sa.Table(
    "chunks",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("document_version_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("ordinal", sa.Integer(), nullable=False),
    sa.Column(
        "heading_path",
        postgresql.ARRAY(sa.Text()),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column("text", sa.Text(), nullable=False),
    sa.Column("token_count", sa.Integer(), nullable=False),
    sa.Column("doc_type", sa.Text(), nullable=False),
    sa.Column("doc_date", sa.Date()),
    sa.Column(
        "authoritative",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "restricted",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "is_active",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("true"),
    ),
    # fts is GENERATED ALWAYS AS (to_tsvector('english', text)) STORED in Postgres;
    # declared as a plain column here so Python can read it.
    sa.Column("fts", sa.Text()),
    sa.Column("embedding", Vector(384)),
    sa.Column("embedding_model", sa.Text()),
    sa.Column(
        "feedback_score",
        sa.Float(),
        nullable=False,
        server_default=sa.text("0.0"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Tool cards — drafted and approved summaries for each tool
# ---------------------------------------------------------------------------

t_tool_cards = sa.Table(
    "tool_cards",
    metadata,
    sa.Column(
        "tool_id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
    ),
    sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'draft'")),
    sa.Column(
        "card",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column(
        "evidence",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column("drafted_model", sa.Text()),
    sa.Column("drafted_at", sa.DateTime(timezone=True)),
    sa.Column("approved_by", postgresql.UUID(as_uuid=True)),
    sa.Column("approved_at", sa.DateTime(timezone=True)),
    sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Handover answers — structured answers from the tool handover form
# ---------------------------------------------------------------------------

t_handover_answers = sa.Table(
    "handover_answers",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("tool_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("question_key", sa.Text(), nullable=False),
    sa.Column("answer", sa.Text(), nullable=False),
    sa.Column("answered_by", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "answered_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Quarantine items — files blocked by the secret gate (R1.4)
# ---------------------------------------------------------------------------

t_quarantine_items = sa.Table(
    "quarantine_items",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("path", sa.Text(), nullable=False),
    sa.Column("rule", sa.Text(), nullable=False),
    sa.Column("line_number", sa.Integer()),
    sa.Column("resolved_at", sa.DateTime(timezone=True)),
    sa.Column("resolved_by", postgresql.UUID(as_uuid=True)),
    sa.Column("resolution_note", sa.Text()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Registry snapshots — Drive spreadsheet read history (R1.2)
# ---------------------------------------------------------------------------

t_registry_snapshots = sa.Table(
    "registry_snapshots",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("row_count", sa.Integer(), nullable=False),
    sa.Column(
        "issues",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'[]'"),
    ),
    sa.Column(
        "snapshot_data",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column(
        "taken_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Conversations — one per chat session
# ---------------------------------------------------------------------------

t_conversations = sa.Table(
    "conversations",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("channel", sa.Text(), nullable=False, server_default=sa.text("'web'")),
    sa.Column("host_tool_id", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column(
        "last_message_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Messages — individual turns within a conversation
# ---------------------------------------------------------------------------

t_messages = sa.Table(
    "messages",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("role", sa.Text(), nullable=False),
    sa.Column("content", sa.Text()),
    sa.Column(
        "abstained",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "cache_hit",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column("input_tokens", sa.Integer()),
    sa.Column("output_tokens", sa.Integer()),
    sa.Column("cost_usd", sa.Numeric(precision=10, scale=8)),
    sa.Column("details", postgresql.JSONB()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Citations — chunks cited in an assistant message
# ---------------------------------------------------------------------------

t_citations = sa.Table(
    "citations",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("chunk_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("citation_index", sa.Integer(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Feedback — thumbs up/down on assistant messages
# ---------------------------------------------------------------------------

t_feedback = sa.Table(
    "feedback",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("rating", sa.SmallInteger(), nullable=False),
    sa.Column("reason", sa.Text()),
    sa.Column("question_text", sa.Text()),
    sa.Column("answer_text", sa.Text()),
    sa.Column("tool_id", postgresql.UUID(as_uuid=True)),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
)

# ---------------------------------------------------------------------------
# Feedback digests — one row per weekly self-improving run (R1.15)
# ---------------------------------------------------------------------------

t_feedback_digests = sa.Table(
    "feedback_digests",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "run_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("window_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("window_to", sa.DateTime(timezone=True), nullable=False),
    sa.Column("total_pos", sa.Integer(), nullable=False),
    sa.Column("total_neg", sa.Integer(), nullable=False),
    sa.Column(
        "stats",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column(
        "actions_taken",
        postgresql.JSONB(),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
)

# ---------------------------------------------------------------------------
# Answer cache — keyed by (space, question embedding hash)
# ---------------------------------------------------------------------------

t_answer_cache = sa.Table(
    "answer_cache",
    metadata,
    sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("space_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("cache_key", sa.Text(), nullable=False),
    sa.Column("answer", sa.Text(), nullable=False),
    sa.Column(
        "chunk_ids",
        postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
        nullable=False,
        server_default=sa.text("'{}'"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("invalidated_at", sa.DateTime(timezone=True)),
)
