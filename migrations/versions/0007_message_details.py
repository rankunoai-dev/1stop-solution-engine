"""Keep the agent's plan and what it did with the message.

Tables changed:
  messages — adds details jsonb: {"plan": ..., "activity": [...]} for answers of the
  chat agent.  A chat that is opened again then shows the plan as it was.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add messages.details."""
    op.execute("ALTER TABLE onestop.messages ADD COLUMN details jsonb")


def downgrade() -> None:
    """Remove messages.details."""
    op.execute("ALTER TABLE onestop.messages DROP COLUMN IF EXISTS details")
