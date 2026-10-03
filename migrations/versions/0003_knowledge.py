"""Knowledge base tables: tools, sources, documents, chunks, cards, chat (R1).

Creates the full knowledge-base schema that powers ingestion (R1.2–R1.8),
hybrid retrieval (R1.9), tool cards (R1.11), answer pipeline (R1.12), and
the chat UI (R1.13).

Tables created:
  tools, sources, documents, document_versions, chunks,
  tool_cards, handover_answers, quarantine_items, registry_snapshots,
  conversations, messages, citations, feedback, answer_cache

``documents`` and ``document_versions`` have a mutual FK
(documents.current_version_id ↔ document_versions.document_id).  We
resolve the cycle by creating both tables first with DEFERRABLE INITIALLY
DEFERRED constraints, then adding the cross-FK as a separate ALTER TABLE.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-03
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create all 14 knowledge-base tables and their indexes."""
    # ------------------------------------------------------------------
    # tools — one row per registered tool / skill / utility
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.tools (
            id               uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id         uuid        NOT NULL
                                             REFERENCES onestop.spaces(id),
            slug             text        NOT NULL,
            name             text        NOT NULL,
            summary          text,
            status           text        NOT NULL DEFAULT 'active'
                                             CHECK (status IN (
                                                 'active',
                                                 'in_development',
                                                 'deprecated',
                                                 'archived'
                                             )),
            is_stable        boolean     NOT NULL DEFAULT false,
            author_name      text,
            author_email     text,
            maintainer_email text,
            registry_row_key text,
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_tools_slug UNIQUE (slug)
        )
        """
    )
    op.execute("CREATE INDEX idx_tools_space_status ON onestop.tools (space_id, status)")

    # ------------------------------------------------------------------
    # sources — pointers to GitHub repos, Drive files, and the registry
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.sources (
            id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id        uuid        NOT NULL
                                            REFERENCES onestop.spaces(id),
            tool_id         uuid        REFERENCES onestop.tools(id),
            kind            text        NOT NULL
                                            CHECK (kind IN (
                                                'github_repo',
                                                'drive_registry',
                                                'drive_file',
                                                'manual'
                                            )),
            locator         jsonb       NOT NULL DEFAULT '{}',
            onestop_yaml    jsonb,
            last_revision   text,
            last_synced_at  timestamptz,
            status          text        NOT NULL DEFAULT 'active',
            status_detail   text,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_sources_tool ON onestop.sources (tool_id) WHERE tool_id IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # documents — one row per file tracked across revisions
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.documents (
            id                 uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id           uuid        NOT NULL
                                               REFERENCES onestop.spaces(id),
            tool_id            uuid        NOT NULL
                                               REFERENCES onestop.tools(id),
            source_id          uuid        NOT NULL
                                               REFERENCES onestop.sources(id),
            path               text        NOT NULL,
            title              text,
            doc_type           text        NOT NULL
                                               CHECK (doc_type IN (
                                                   'readme',
                                                   'guide',
                                                   'adr',
                                                   'status_note',
                                                   'agent_file',
                                                   'api_spec',
                                                   'faq',
                                                   'card',
                                                   'other'
                                               )),
            adr_status         text        CHECK (adr_status IN (
                                               'accepted',
                                               'superseded',
                                               'amends'
                                           )),
            authoritative      boolean     NOT NULL DEFAULT false,
            restricted         boolean     NOT NULL DEFAULT false,
            doc_date           date,
            current_version_id uuid,
            is_deleted         boolean     NOT NULL DEFAULT false,
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_documents_source_path UNIQUE (source_id, path)
        )
        """
    )
    op.execute("CREATE INDEX idx_documents_tool ON onestop.documents (tool_id, is_deleted)")

    # ------------------------------------------------------------------
    # document_versions — one row per fetched revision of a document
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.document_versions (
            id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id  uuid        NOT NULL
                                         REFERENCES onestop.documents(id),
            revision     text        NOT NULL,
            content_hash text        NOT NULL,
            raw_content  text        NOT NULL,
            byte_size    int         NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_document_versions_document"
        " ON onestop.document_versions (document_id, created_at DESC)"
    )

    # Cross-FK: documents → document_versions (resolves the mutual reference)
    op.execute(
        """
        ALTER TABLE onestop.documents
            ADD CONSTRAINT fk_documents_current_version
            FOREIGN KEY (current_version_id)
            REFERENCES onestop.document_versions(id)
            DEFERRABLE INITIALLY DEFERRED
        """
    )

    # ------------------------------------------------------------------
    # chunks — text segments with vector + FTS + trigram search
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.chunks (
            id                  uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id            uuid        NOT NULL
                                                REFERENCES onestop.spaces(id),
            tool_id             uuid        NOT NULL
                                                REFERENCES onestop.tools(id),
            document_version_id uuid        NOT NULL
                                                REFERENCES onestop.document_versions(id),
            ordinal             int         NOT NULL,
            heading_path        text[]      NOT NULL DEFAULT '{}',
            text                text        NOT NULL,
            token_count         int         NOT NULL,
            doc_type            text        NOT NULL,
            doc_date            date,
            authoritative       boolean     NOT NULL DEFAULT false,
            restricted          boolean     NOT NULL DEFAULT false,
            is_active           boolean     NOT NULL DEFAULT true,
            fts                 tsvector    GENERATED ALWAYS AS (
                                                to_tsvector('english', text)
                                            ) STORED,
            embedding           vector(384),
            embedding_model     text,
            created_at          timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_chunks_fts ON onestop.chunks USING gin (fts)")
    op.execute("CREATE INDEX idx_chunks_text_trgm ON onestop.chunks USING gin (text gin_trgm_ops)")
    op.execute("CREATE INDEX idx_chunks_active ON onestop.chunks (space_id, tool_id, is_active)")
    # HNSW vector index (requires embeddings; created now; empty at first sync)
    op.execute(
        """
        CREATE INDEX idx_chunks_embedding
        ON onestop.chunks
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
        """
    )

    # ------------------------------------------------------------------
    # tool_cards — one row per tool; states: draft → in_review → published
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.tool_cards (
            tool_id       uuid        PRIMARY KEY
                                          REFERENCES onestop.tools(id),
            state         text        NOT NULL DEFAULT 'draft'
                                          CHECK (state IN (
                                              'draft',
                                              'in_review',
                                              'published',
                                              'deprecated',
                                              'archived'
                                          )),
            card          jsonb       NOT NULL DEFAULT '{}',
            evidence      jsonb       NOT NULL DEFAULT '{}',
            drafted_model text,
            drafted_at    timestamptz,
            approved_by   uuid        REFERENCES onestop.users(id),
            approved_at   timestamptz,
            version       int         NOT NULL DEFAULT 1,
            updated_at    timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # ------------------------------------------------------------------
    # handover_answers — structured answers from the tool handover form
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.handover_answers (
            id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            tool_id      uuid        NOT NULL
                                         REFERENCES onestop.tools(id),
            question_key text        NOT NULL,
            answer       text        NOT NULL,
            answered_by  uuid        REFERENCES onestop.users(id),
            answered_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_handover_answers_tool ON onestop.handover_answers (tool_id)")

    # ------------------------------------------------------------------
    # quarantine_items — files flagged by the secret gate (R1.4)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.quarantine_items (
            id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id        uuid        NOT NULL
                                            REFERENCES onestop.spaces(id),
            source_id       uuid        NOT NULL
                                            REFERENCES onestop.sources(id),
            path            text        NOT NULL,
            rule            text        NOT NULL,
            line_number     int,
            resolved_at     timestamptz,
            resolved_by     uuid        REFERENCES onestop.users(id),
            resolution_note text,
            created_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_quarantine_source"
        " ON onestop.quarantine_items (source_id)"
        " WHERE resolved_at IS NULL"
    )

    # ------------------------------------------------------------------
    # registry_snapshots — Drive registry read history (R1.2)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.registry_snapshots (
            id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id     uuid        NOT NULL
                                          REFERENCES onestop.sources(id),
            row_count     int         NOT NULL,
            issues        jsonb       NOT NULL DEFAULT '[]',
            snapshot_data jsonb       NOT NULL DEFAULT '{}',
            taken_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_registry_snapshots_source"
        " ON onestop.registry_snapshots (source_id, taken_at DESC)"
    )

    # ------------------------------------------------------------------
    # conversations — one per chat session
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.conversations (
            id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id        uuid        NOT NULL
                                            REFERENCES onestop.spaces(id),
            user_id         uuid        NOT NULL
                                            REFERENCES onestop.users(id),
            channel         text        NOT NULL DEFAULT 'web'
                                            CHECK (channel IN (
                                                'web',
                                                'widget',
                                                'api'
                                            )),
            host_tool_id    uuid        REFERENCES onestop.tools(id),
            created_at      timestamptz NOT NULL DEFAULT now(),
            last_message_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_conversations_user"
        " ON onestop.conversations (user_id, last_message_at DESC)"
    )

    # ------------------------------------------------------------------
    # messages — individual turns within a conversation
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.messages (
            id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id uuid        NOT NULL
                                            REFERENCES onestop.conversations(id),
            role            text        NOT NULL
                                            CHECK (role IN ('user', 'assistant')),
            content         text,
            abstained       boolean     NOT NULL DEFAULT false,
            cache_hit       boolean     NOT NULL DEFAULT false,
            input_tokens    int,
            output_tokens   int,
            cost_usd        numeric(10, 8),
            created_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_messages_conversation ON onestop.messages (conversation_id, created_at)"
    )
    # Index for the 180-day content cleanup job (D-23)
    op.execute(
        "CREATE INDEX idx_messages_cleanup"
        " ON onestop.messages (created_at)"
        " WHERE content IS NOT NULL"
    )

    # ------------------------------------------------------------------
    # citations — chunks cited in an assistant message
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.citations (
            id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            message_id     uuid        NOT NULL
                                           REFERENCES onestop.messages(id),
            chunk_id       uuid        NOT NULL
                                           REFERENCES onestop.chunks(id),
            citation_index int         NOT NULL,
            created_at     timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_citations_message ON onestop.citations (message_id)")

    # ------------------------------------------------------------------
    # feedback — thumbs up/down on assistant messages
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.feedback (
            id         uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            message_id uuid        NOT NULL
                                       REFERENCES onestop.messages(id),
            user_id    uuid        NOT NULL
                                       REFERENCES onestop.users(id),
            rating     smallint    NOT NULL
                                       CHECK (rating IN (-1, 1)),
            reason     text,
            created_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_feedback_message_user UNIQUE (message_id, user_id)
        )
        """
    )

    # ------------------------------------------------------------------
    # answer_cache — keyed by (space, question embedding hash)
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.answer_cache (
            id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            space_id       uuid        NOT NULL
                                           REFERENCES onestop.spaces(id),
            cache_key      text        NOT NULL,
            answer         text        NOT NULL,
            chunk_ids      uuid[]      NOT NULL DEFAULT '{}',
            created_at     timestamptz NOT NULL DEFAULT now(),
            expires_at     timestamptz NOT NULL,
            invalidated_at timestamptz,
            CONSTRAINT uq_answer_cache_key UNIQUE (cache_key)
        )
        """
    )
    op.execute(
        "CREATE INDEX idx_answer_cache_expires"
        " ON onestop.answer_cache (expires_at)"
        " WHERE invalidated_at IS NULL"
    )


def downgrade() -> None:
    """Drop all 14 knowledge-base tables in reverse dependency order."""
    # Drop in reverse dependency order
    op.execute("DROP TABLE IF EXISTS onestop.answer_cache")
    op.execute("DROP TABLE IF EXISTS onestop.feedback")
    op.execute("DROP TABLE IF EXISTS onestop.citations")
    op.execute("DROP TABLE IF EXISTS onestop.messages")
    op.execute("DROP TABLE IF EXISTS onestop.conversations")
    op.execute("DROP TABLE IF EXISTS onestop.registry_snapshots")
    op.execute("DROP TABLE IF EXISTS onestop.quarantine_items")
    op.execute("DROP TABLE IF EXISTS onestop.handover_answers")
    op.execute("DROP TABLE IF EXISTS onestop.tool_cards")
    op.execute("DROP TABLE IF EXISTS onestop.chunks")
    # Remove the cross-FK before dropping either side
    op.execute(
        "ALTER TABLE onestop.documents DROP CONSTRAINT IF EXISTS fk_documents_current_version"
    )
    op.execute("DROP TABLE IF EXISTS onestop.document_versions")
    op.execute("DROP TABLE IF EXISTS onestop.documents")
    op.execute("DROP TABLE IF EXISTS onestop.sources")
    op.execute("DROP TABLE IF EXISTS onestop.tools")
