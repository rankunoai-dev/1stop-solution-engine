"""Remember which version of a file was read, and stop the weekly rating summary.

Tables changed:
  documents — adds source_hash text: what the source (GitHub, Google Drive) said
  about the file when it was last read.  A sync downloads only files for which
  this changed.
  schedules — removes feedback_digest; users can no longer rate answers.

Every synced source is read once more, which fills in the new column and writes the
new chunk headers.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add documents.source_hash and have every source read once more."""
    op.execute("ALTER TABLE onestop.documents ADD COLUMN source_hash text")
    op.execute(
        "UPDATE onestop.sources SET last_revision = NULL "
        "WHERE kind IN ('github_repo', 'drive_file')"
    )
    # Read every source once more, and index the published tool cards and FAQs again.
    # The jobs wait ten minutes so the upgrade can finish first.  That delay does NOT
    # stop an old worker from claiming them: stop old workers before running this.
    op.execute(
        """
        INSERT INTO onestop.jobs (kind, payload, idempotency_key, run_after)
        SELECT 'ingestion.sync_source', jsonb_build_object('source_id', id),
               'sync-again-0006-' || id, now() + interval '10 minutes'
        FROM onestop.sources
        WHERE status = 'active' AND kind IN ('github_repo', 'drive_file')
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO onestop.jobs (kind, payload, idempotency_key, run_after)
        SELECT 'ingestion.index_document', jsonb_build_object('document_id', d.id),
               'index-again-0006-' || d.current_version_id, now() + interval '10 minutes'
        FROM onestop.documents d
        JOIN onestop.sources s ON s.id = d.source_id
        WHERE s.kind NOT IN ('github_repo', 'drive_file')
          AND d.current_version_id IS NOT NULL AND NOT d.is_deleted
        ON CONFLICT DO NOTHING
        """
    )
    op.execute("DELETE FROM onestop.schedules WHERE name = 'feedback_digest'")
    op.execute(
        "DELETE FROM onestop.jobs WHERE kind = 'feedback_digest' AND status IN ('queued', 'failed')"
    )


def downgrade() -> None:
    """Remove documents.source_hash and bring the weekly rating summary back."""
    op.execute(
        "INSERT INTO onestop.schedules (name, interval, next_run_at, enabled) "
        "VALUES ('feedback_digest', '7 days', now() + interval '7 days', true) "
        "ON CONFLICT (name) DO NOTHING"
    )
    op.execute("ALTER TABLE onestop.documents DROP COLUMN IF EXISTS source_hash")
