"""Feedback digest job handler — weekly self-improving signal loop (R1.15).

Runs weekly (seeded in migration 0004):
  - Loads negative and positive feedback since the last digest window.
  - Invalidates answer_cache rows whose chunk_ids overlap with cited
    negative-feedback messages.
  - Adjusts feedback_score on chunks by ±0.1 per citation, clamped [-1, 1].
  - Writes one feedback_digests row with stats and a summary of actions taken.
  - Updates the settings_kv window boundary so re-runs are idempotent.

No LLM calls — zero additional spend (ADR 0005/0008).
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.platform import jobs
from src.modules.platform.db import transaction
from src.modules.platform.tables import (
    t_answer_cache,
    t_audit_log,
    t_feedback_digests,
    t_settings_kv,
)

__all__ = [
    "FEEDBACK_DIGEST_KIND",
    "register_handlers",
]

_logger = logging.getLogger(__name__)

FEEDBACK_DIGEST_KIND: str = "feedback_digest"
_WINDOW_KEY: str = "feedback_digest.last_window_to"
_MIN_NEGATIVES: int = 2


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


async def _handle_feedback_digest(job: jobs.ClaimedJob) -> None:
    """Weekly feedback digest: invalidate caches, adjust chunk scores, write digest."""
    _ = job  # payload unused
    async with transaction() as conn:
        await _run(conn)


def register_handlers() -> None:
    """Register the feedback digest handler with the job dispatcher.

    Call this at worker startup before the worker loop begins polling.
    """
    jobs.register(FEEDBACK_DIGEST_KIND, _handle_feedback_digest)


# ---------------------------------------------------------------------------
# Core run
# ---------------------------------------------------------------------------


async def _run(conn: AsyncConnection) -> None:
    window_from = await _last_window_to(conn)
    window_to = datetime.now(UTC)

    neg_rows = await _load_negative_feedback(conn, window_from, window_to)
    pos_rows = await _load_positive_feedback(conn, window_from, window_to)

    msg_ids = [r["message_id"] for r in neg_rows if r.get("message_id")]
    cache_ids = await _invalidate_caches(conn, msg_ids)
    chunk_updates = await _adjust_chunk_scores(conn, neg_rows, pos_rows)

    stats = _build_stats(neg_rows, chunk_updates)
    actions: dict[str, Any] = {
        "cache_invalidations": len(cache_ids),
        "cache_ids_invalidated": [str(c) for c in cache_ids],
        "chunk_score_updates": len(chunk_updates),
    }

    await conn.execute(
        sa.insert(t_feedback_digests).values(
            window_from=window_from,
            window_to=window_to,
            total_pos=len(pos_rows),
            total_neg=len(neg_rows),
            stats=stats,
            actions_taken=actions,
        )
    )
    await _update_window_key(conn, window_to)
    await _write_audit(conn, len(neg_rows), len(cache_ids), len(chunk_updates))

    _logger.info(
        "feedback_digest: neg=%d pos=%d caches_invalidated=%d chunks_adjusted=%d",
        len(neg_rows),
        len(pos_rows),
        len(cache_ids),
        len(chunk_updates),
    )


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


async def _last_window_to(conn: AsyncConnection) -> datetime:
    """Return the end of the last digest window, or epoch if first run."""
    row = await conn.execute(
        sa.select(t_settings_kv.c.value).where(t_settings_kv.c.key == _WINDOW_KEY)
    )
    val = row.scalar_one_or_none()
    if val is None:
        return datetime(2000, 1, 1, tzinfo=UTC)
    return datetime.fromisoformat(str(val))  # type: ignore[unreachable]


async def _load_negative_feedback(
    conn: AsyncConnection,
    from_: datetime,
    to: datetime,
) -> list[dict[str, Any]]:
    result = await conn.execute(
        sa.text("""
            SELECT f.id, f.message_id, f.tool_id, f.reason,
                   array_agg(ci.chunk_id)
                       FILTER (WHERE ci.chunk_id IS NOT NULL) AS chunk_ids
            FROM onestop.feedback f
            LEFT JOIN onestop.citations ci ON ci.message_id = f.message_id
            WHERE f.rating = -1
              AND f.created_at >= :from_
              AND f.created_at <  :to_
            GROUP BY f.id, f.message_id, f.tool_id, f.reason
        """),
        {"from_": from_, "to_": to},
    )
    return [dict(r) for r in result.mappings().fetchall()]


async def _load_positive_feedback(
    conn: AsyncConnection,
    from_: datetime,
    to: datetime,
) -> list[dict[str, Any]]:
    result = await conn.execute(
        sa.text("""
            SELECT f.id, f.message_id,
                   array_agg(ci.chunk_id)
                       FILTER (WHERE ci.chunk_id IS NOT NULL) AS chunk_ids
            FROM onestop.feedback f
            LEFT JOIN onestop.citations ci ON ci.message_id = f.message_id
            WHERE f.rating = 1
              AND f.created_at >= :from_
              AND f.created_at <  :to_
            GROUP BY f.id, f.message_id
        """),
        {"from_": from_, "to_": to},
    )
    return [dict(r) for r in result.mappings().fetchall()]


async def _invalidate_caches(
    conn: AsyncConnection,
    message_ids: list[Any],
) -> list[Any]:
    """Invalidate cached answers that collected at least two negative ratings.

    Each message can only be rated once (by the owner of the conversation), so
    ratings are counted across every message that served the same cached text:
    the original answer plus all later cache hits.  Ratings from earlier digest
    windows count too; *message_ids* only selects which answers to look at.
    """
    if not message_ids:
        return []
    result = await conn.execute(
        sa.text("""
            SELECT ac.id
            FROM onestop.answer_cache ac
            JOIN onestop.messages m
              ON m.role = 'assistant'
             AND m.content = ac.answer
             AND m.created_at >= ac.created_at
            JOIN onestop.feedback f ON f.message_id = m.id AND f.rating = -1
            WHERE ac.invalidated_at IS NULL
            GROUP BY ac.id
            HAVING COUNT(DISTINCT f.id) >= :min_negatives
               AND BOOL_OR(m.id = ANY(CAST(:msg_ids AS uuid[])))
        """),
        {"msg_ids": [str(m) for m in message_ids], "min_negatives": _MIN_NEGATIVES},
    )
    cache_ids = [r[0] for r in result.fetchall()]
    if cache_ids:
        await conn.execute(
            sa.update(t_answer_cache)
            .where(
                t_answer_cache.c.id.in_(cache_ids),
                t_answer_cache.c.invalidated_at.is_(None),
            )
            .values(invalidated_at=sa.text("now()"))
        )
    return cache_ids


async def _adjust_chunk_scores(
    conn: AsyncConnection,
    neg_rows: list[dict[str, Any]],
    pos_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Adjust feedback_score on chunks by ±0.1 per citation, clamped to [-1.0, 1.0]."""
    neg_counts: Counter[str] = Counter()
    pos_counts: Counter[str] = Counter()

    for row in neg_rows:
        for cid in row.get("chunk_ids") or []:
            neg_counts[str(cid)] += 1
    for row in pos_rows:
        for cid in row.get("chunk_ids") or []:
            pos_counts[str(cid)] += 1

    updates: list[dict[str, Any]] = []
    for cid in set(neg_counts) | set(pos_counts):
        delta = round(pos_counts[cid] * 0.1 - neg_counts[cid] * 0.1, 6)
        if delta == 0.0:
            continue
        await conn.execute(
            sa.text(
                "UPDATE onestop.chunks"
                " SET feedback_score = GREATEST(-1.0, LEAST(1.0, feedback_score + :delta))"
                " WHERE id = CAST(:chunk_id AS uuid)"
            ),
            {"delta": delta, "chunk_id": cid},
        )
        updates.append({"chunk_id": cid, "delta": delta})

    return updates


def _build_stats(
    neg_rows: list[dict[str, Any]],
    chunk_updates: list[dict[str, Any]],
) -> dict[str, Any]:
    tool_neg: Counter[str] = Counter()
    neg_chunk_count: Counter[str] = Counter()

    for r in neg_rows:
        if r.get("tool_id"):
            tool_neg[str(r["tool_id"])] += 1
        for cid in r.get("chunk_ids") or []:
            neg_chunk_count[str(cid)] += 1

    reasons = [r["reason"] for r in neg_rows if r.get("reason")]

    return {
        "by_tool": [{"tool_id": tid, "neg": cnt} for tid, cnt in tool_neg.most_common(20)],
        "top_neg_chunks": [
            {"chunk_id": cid, "neg_citation_count": cnt}
            for cid, cnt in neg_chunk_count.most_common(10)
        ],
        "sample_reasons": reasons[:20],
        "chunk_adjustments": chunk_updates[:50],
    }


async def _update_window_key(conn: AsyncConnection, window_to: datetime) -> None:
    await conn.execute(
        pg_insert(t_settings_kv)
        .values(key=_WINDOW_KEY, value=window_to.isoformat())
        .on_conflict_do_update(
            index_elements=["key"],
            set_={"value": window_to.isoformat()},
        )
    )


async def _write_audit(
    conn: AsyncConnection,
    neg_count: int,
    cache_count: int,
    chunk_count: int,
) -> None:
    await conn.execute(
        sa.insert(t_audit_log).values(
            action="feedback_digest.ran",
            target="feedback_digests",
            detail={
                "negative_feedback_processed": neg_count,
                "caches_invalidated": cache_count,
                "chunks_adjusted": chunk_count,
            },
        )
    )
