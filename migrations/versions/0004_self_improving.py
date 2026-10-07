"""Self-improving feedback loop schema (R1.15).

Extends the feedback and chunks tables with signal columns, adds the
feedback_digests table, and seeds the weekly feedback_digest schedule.

Tables changed:
  feedback     — adds question_text, answer_text, tool_id (all nullable;
                 existing rows have no data)
  chunks       — adds feedback_score FLOAT DEFAULT 0.0

Tables created:
  feedback_digests — one row per weekly digest run

Schedule seeded:
  feedback_digest — every 7 days (enabled=true, runs first time in 7 days)

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-07
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Extend feedback + chunks; create feedback_digests; seed schedule."""
    # ------------------------------------------------------------------
    # feedback — three new nullable snapshot columns
    # ------------------------------------------------------------------
    op.execute(
        """
        ALTER TABLE onestop.feedback
            ADD COLUMN question_text text,
            ADD COLUMN answer_text   text,
            ADD COLUMN tool_id       uuid REFERENCES onestop.tools(id)
        """
    )

    # ------------------------------------------------------------------
    # chunks — feedback signal score (starts at 0.0, clamped ±1.0)
    # ------------------------------------------------------------------
    op.execute("ALTER TABLE onestop.chunks ADD COLUMN feedback_score float NOT NULL DEFAULT 0.0")

    # ------------------------------------------------------------------
    # feedback_digests — one row per weekly digest run
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE onestop.feedback_digests (
            id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
            run_at        timestamptz NOT NULL    DEFAULT now(),
            window_from   timestamptz NOT NULL,
            window_to     timestamptz NOT NULL,
            total_pos     integer     NOT NULL,
            total_neg     integer     NOT NULL,
            stats         jsonb       NOT NULL    DEFAULT '{}',
            actions_taken jsonb       NOT NULL    DEFAULT '{}'
        )
        """
    )

    # ------------------------------------------------------------------
    # Schedule row — fires 7 days from migration time
    # ------------------------------------------------------------------
    op.execute(
        """
        INSERT INTO onestop.schedules (name, interval, next_run_at, enabled)
        VALUES (
            'feedback_digest',
            INTERVAL '7 days',
            now() + INTERVAL '7 days',
            true
        )
        ON CONFLICT (name) DO NOTHING
        """
    )


def downgrade() -> None:
    """Reverse the self-improving schema changes."""
    op.execute("DELETE FROM onestop.schedules WHERE name = 'feedback_digest'")
    op.execute("DROP TABLE IF EXISTS onestop.feedback_digests")
    op.execute("ALTER TABLE onestop.chunks DROP COLUMN IF EXISTS feedback_score")
    op.execute(
        """
        ALTER TABLE onestop.feedback
            DROP COLUMN IF EXISTS question_text,
            DROP COLUMN IF EXISTS answer_text,
            DROP COLUMN IF EXISTS tool_id
        """
    )
