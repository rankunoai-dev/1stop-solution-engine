"""Address of each document, so that citations can link to it.

Tables changed:
  documents — adds url text (nullable; tool cards and FAQs have none)

The stored revision of every synced source is cleared, so the next sync reads it
again and fills in the addresses.  That first sync has no stored file hashes yet, so
it embeds every file once more (local model, no LLM cost) and drops the cached
answers built from them.  Later syncs embed only the files that changed.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add documents.url and have every source read once more."""
    op.execute("ALTER TABLE onestop.documents ADD COLUMN url text")
    op.execute(
        "UPDATE onestop.sources SET last_revision = NULL "
        "WHERE kind IN ('github_repo', 'drive_file')"
    )


def downgrade() -> None:
    """Remove documents.url."""
    op.execute("ALTER TABLE onestop.documents DROP COLUMN IF EXISTS url")
