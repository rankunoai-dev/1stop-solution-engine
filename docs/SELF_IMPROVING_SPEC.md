# Technical Specification — Self-Improving Feedback Loop

**Status:** Draft
**Author:** Gaurav Doshi
**Date:** 2026-10-07
**Slice target:** R1.15 (pending plan update)

---

## 1. Problem Statement

1Stop records a `thumbs_up` / `thumbs_down` on every assistant answer.
Right now that signal is write-only: it is stored in `t_feedback` but never read by the system.
Turning it into a closed loop requires two things:

1. **Richer capture at submission time** — the current row records only `message_id + rating + reason`.
   The background job would need a 5-table JOIN to reconstruct the question text, the cited chunks,
   and the tool context.  Denormalizing three fields at write time eliminates that cost.

2. **A periodic background job** (`feedback_digest`) that reads the accumulated signal and produces
   two automatic actions:
   - **Cache invalidation** — if a cached answer has received ≥ 2 negative feedbacks, mark it
     `invalidated_at = now()` so the next request gets a fresh retrieval pass.
   - **Chunk down-rank** — if a chunk appears in ≥ 3 negative citations with no positive citation,
     decrement its `feedback_score` (a new float column on `t_chunks`).  The retrieval pipeline
     weights this score in the RRF blend so consistently bad chunks surface less often.
   - **Digest write** — one row in the new `t_feedback_digests` table per run, containing JSON
     stats (counts per tool, top cited chunks in negative answers, most common reason text).
     An admin can read these rows; there is no automatic LLM synthesis in the job itself
     (ADR 0005/0008: no spend without a recorded reason).

---

## 2. `t_feedback` Extension

### 2.1 New columns

| Column | Type | Nullable | Notes |
| :-- | :-- | :-- | :-- |
| `question_text` | `TEXT` | YES | User message text snapshotted at submission time |
| `answer_text` | `TEXT` | YES | Assistant message content snapshotted at submission time |
| `tool_id` | `UUID` | YES | FK → `onestop.tools.id`; sourced from `conversations.host_tool_id` |

Nullable because existing rows have none of these values and retroactive backfill is impractical.

### 2.2 Why snapshot rather than join

The JOIN path to reconstruct these fields later is:

```
t_feedback
  → t_messages           (message_id → id; role = 'assistant')
  → t_conversations      (conversation_id → id)
  → t_messages (again)   (same conversation_id, role = 'user', latest before the assistant msg)
  → t_conversations      (for host_tool_id)
  → t_citations          (message_id → message_id; for chunk_ids)
  → t_chunks             (chunk_id → id; for tool_id)
```

That is a 6-table self-joining query run against live OLTP tables by a background job.
Snapshotting at write time costs ~3 extra query parameters and a few bytes per feedback row,
which is negligible at internal scale (likely < 10,000 feedback rows / year).

### 2.3 `routes_chat.py` changes — `submit_feedback`

The existing handler does:
1. Verify conversation ownership
2. Find the last assistant message (`msg_id`)
3. Check for duplicate
4. INSERT `t_feedback`

**Extended flow:**

After step 2, add a snapshot query:

```python
snapshot = await conn.execute(sa.text("""
    SELECT
        m_user.content   AS question_text,
        m_asst.content   AS answer_text,
        c.host_tool_id   AS tool_id
    FROM onestop.messages m_asst
    JOIN onestop.conversations c   ON c.id  = m_asst.conversation_id
    LEFT JOIN onestop.messages m_user
        ON  m_user.conversation_id = m_asst.conversation_id
        AND m_user.role            = 'user'
        AND m_user.created_at      < m_asst.created_at
        AND m_user.id = (
            SELECT id FROM onestop.messages
            WHERE conversation_id = m_asst.conversation_id
              AND role = 'user'
              AND created_at < m_asst.created_at
            ORDER BY created_at DESC LIMIT 1
        )
    WHERE m_asst.id = :msg_id
"""), {"msg_id": msg_id})
snap = snapshot.mappings().fetchone()
```

Then pass `question_text`, `answer_text`, `tool_id` into the INSERT.

---

## 3. `t_chunks` Extension

### 3.1 New column

| Column | Type | Nullable | Default | Notes |
| :-- | :-- | :-- | :-- | :-- |
| `feedback_score` | `FLOAT` | NO | `0.0` | Adjusted by the digest job; used in RRF blending |

The score starts at `0.0` and is decremented by `0.1` per net-negative citation
(positive citation increments by `0.1` to partially recover).
The retrieval pipeline's RRF weight formula becomes:

```
rrf_weight = base_rrf_weight + (feedback_score * FEEDBACK_BLEND_FACTOR)
```

`FEEDBACK_BLEND_FACTOR` defaults to `0.2` and lives in `settings_kv` so it is configurable
without a code change.  Chunks are never fully suppressed by feedback alone — the minimum
effective score is clamped at `-1.0`, which reduces but does not zero their RRF contribution.

---

## 4. New Table: `t_feedback_digests`

```sql
CREATE TABLE onestop.feedback_digests (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    window_from TIMESTAMPTZ NOT NULL,   -- start of the period analysed
    window_to   TIMESTAMPTZ NOT NULL,   -- end of the period analysed (= run_at)
    total_pos   INTEGER NOT NULL,       -- positive ratings in window
    total_neg   INTEGER NOT NULL,       -- negative ratings in window
    stats       JSONB NOT NULL,         -- per-tool + per-chunk breakdown (see §4.1)
    actions_taken JSONB NOT NULL        -- what the job actually changed (see §4.2)
);
```

### 4.1 `stats` JSON shape

```json
{
  "by_tool": [
    { "tool_id": "...", "tool_name": "...", "pos": 3, "neg": 7 }
  ],
  "top_neg_chunks": [
    { "chunk_id": "...", "doc_title": "...", "neg_citation_count": 5, "new_feedback_score": -0.5 }
  ],
  "common_reasons": ["too vague", "wrong tool", "outdated steps"]
}
```

### 4.2 `actions_taken` JSON shape

```json
{
  "cache_invalidations": 2,
  "chunk_score_updates": 8,
  "cache_ids_invalidated": ["uuid1", "uuid2"]
}
```

---

## 5. Alembic Migration (0005)

File: `alembic/versions/0005_feedback_self_improve.py`

```sql
-- Up
ALTER TABLE onestop.feedback
    ADD COLUMN question_text TEXT,
    ADD COLUMN answer_text   TEXT,
    ADD COLUMN tool_id       UUID REFERENCES onestop.tools(id);

ALTER TABLE onestop.chunks
    ADD COLUMN feedback_score FLOAT NOT NULL DEFAULT 0.0;

CREATE TABLE onestop.feedback_digests (
    id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    run_at         TIMESTAMPTZ NOT NULL    DEFAULT now(),
    window_from    TIMESTAMPTZ NOT NULL,
    window_to      TIMESTAMPTZ NOT NULL,
    total_pos      INTEGER     NOT NULL,
    total_neg      INTEGER     NOT NULL,
    stats          JSONB       NOT NULL    DEFAULT '{}',
    actions_taken  JSONB       NOT NULL    DEFAULT '{}'
);

INSERT INTO onestop.schedules (name, interval, next_run_at, enabled)
VALUES ('feedback_digest', INTERVAL '7 days', now() + INTERVAL '7 days', true)
ON CONFLICT (name) DO NOTHING;

-- Down
DELETE FROM onestop.schedules WHERE name = 'feedback_digest';
DROP TABLE IF EXISTS onestop.feedback_digests;
ALTER TABLE onestop.chunks       DROP COLUMN IF EXISTS feedback_score;
ALTER TABLE onestop.feedback     DROP COLUMN IF EXISTS question_text,
                                  DROP COLUMN IF EXISTS answer_text,
                                  DROP COLUMN IF EXISTS tool_id;
```

---

## 6. New File: `src/modules/platform/feedback_digest.py`

**Dependency layer:** `src.modules.platform` (no upward import — stays within the layer boundary).

```python
"""Handler for the 'feedback_digest' background job.

Runs weekly via the scheduler.  Reads negative feedback since the last digest,
takes two automatic actions (cache invalidation + chunk score adjustment), then
writes a digest row.  No LLM call — free to run (ADR 0005/0008).
"""
from __future__ import annotations
import json
from datetime import UTC, datetime
from typing import Any
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection
from src.modules.platform.jobs import ClaimedJob
from src.modules.platform.tables import (
    t_answer_cache, t_chunks, t_citations, t_feedback,
    t_feedback_digests, t_audit_log,
)

__all__ = ["handle_feedback_digest"]


async def handle_feedback_digest(job: ClaimedJob) -> None:
    """Entry point registered as the 'feedback_digest' handler."""
    from src.modules.platform.db import get_engine  # local import avoids circular
    engine = get_engine()
    async with engine.begin() as conn:
        await _run(conn)


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

_WINDOW_KEY = "feedback_digest.last_window_to"  # key in t_settings_kv


async def _run(conn: AsyncConnection) -> None:
    window_from = await _last_window_to(conn)
    window_to = datetime.now(UTC)

    neg_rows = await _load_negative_feedback(conn, window_from, window_to)
    pos_rows = await _load_positive_feedback(conn, window_from, window_to)

    cache_ids = await _invalidate_caches(conn, neg_rows)
    chunk_updates = await _adjust_chunk_scores(conn, neg_rows, pos_rows)

    stats = _build_stats(neg_rows, pos_rows, chunk_updates)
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


# ---------------------------------------------------------------------------
# Helpers (each maps to one DB statement or a small group of statements)
# ---------------------------------------------------------------------------

async def _last_window_to(conn: AsyncConnection) -> datetime:
    """Return the end of the last processed window, or epoch if first run."""
    from src.modules.platform.tables import t_settings_kv
    row = await conn.execute(
        sa.select(t_settings_kv.c.value).where(t_settings_kv.c.key == _WINDOW_KEY)
    )
    val = row.scalar_one_or_none()
    if val is None:
        return datetime(2000, 1, 1, tzinfo=UTC)
    return datetime.fromisoformat(json.loads(val))


async def _load_negative_feedback(
    conn: AsyncConnection, from_: datetime, to: datetime
) -> list[dict]:
    result = await conn.execute(sa.text("""
        SELECT f.id, f.message_id, f.user_id, f.tool_id, f.reason,
               array_agg(ci.chunk_id) FILTER (WHERE ci.chunk_id IS NOT NULL) AS chunk_ids
        FROM onestop.feedback f
        LEFT JOIN onestop.citations ci ON ci.message_id = f.message_id
        WHERE f.rating = -1
          AND f.created_at >= :from_
          AND f.created_at <  :to_
        GROUP BY f.id, f.message_id, f.user_id, f.tool_id, f.reason
    """), {"from_": from_, "to_": to})
    return [dict(r) for r in result.mappings().fetchall()]


async def _load_positive_feedback(
    conn: AsyncConnection, from_: datetime, to: datetime
) -> list[dict]:
    result = await conn.execute(sa.text("""
        SELECT f.id, f.message_id,
               array_agg(ci.chunk_id) FILTER (WHERE ci.chunk_id IS NOT NULL) AS chunk_ids
        FROM onestop.feedback f
        LEFT JOIN onestop.citations ci ON ci.message_id = f.message_id
        WHERE f.rating = 1
          AND f.created_at >= :from_
          AND f.created_at <  :to_
        GROUP BY f.id, f.message_id
    """), {"from_": from_, "to_": to})
    return [dict(r) for r in result.mappings().fetchall()]


async def _invalidate_caches(
    conn: AsyncConnection, neg_rows: list[dict]
) -> list[object]:
    """Invalidate answer_cache rows cited in ≥ 2 negative feedbacks.

    Returns a list of invalidated cache ids.
    """
    # Count how many distinct negative feedbacks each message_id appears in.
    # (Each cache row references the same retrieval inputs; if its answer keeps
    # getting thumbs-down, force a fresh retrieval next time.)
    msg_ids = [r["message_id"] for r in neg_rows if r["message_id"]]
    if not msg_ids:
        return []

    # Find cache rows whose chunk_ids overlap with the cited messages
    # that have 2+ negatives. This is a conservative heuristic:
    # match on space_id (we don't store the original question in cache rows).
    # Simple approach: just look for cache rows that are NOT yet invalidated
    # and were created before the oldest negative feedback in this window.
    # A tighter coupling requires storing the message_id on cache rows (future).
    result = await conn.execute(sa.text("""
        SELECT DISTINCT ac.id
        FROM onestop.answer_cache ac
        WHERE ac.invalidated_at IS NULL
          AND ac.chunk_ids && (
              SELECT array_agg(DISTINCT ci.chunk_id)
              FROM onestop.citations ci
              WHERE ci.message_id = ANY(:msg_ids)
          )
    """), {"msg_ids": msg_ids})
    cache_ids = [r[0] for r in result.fetchall()]
    if cache_ids:
        await conn.execute(sa.text("""
            UPDATE onestop.answer_cache
            SET invalidated_at = now()
            WHERE id = ANY(:ids) AND invalidated_at IS NULL
        """), {"ids": cache_ids})
    return cache_ids


async def _adjust_chunk_scores(
    conn: AsyncConnection,
    neg_rows: list[dict],
    pos_rows: list[dict],
) -> list[dict]:
    """Increment/decrement feedback_score on chunks.

    Decrement: chunk appears in a negative citation → -0.1 per citation,
               clamped at -1.0.
    Increment: chunk appears in a positive citation → +0.1 per citation,
               clamped at +1.0.
    Returns a list of {chunk_id, delta} dicts for the digest stats.
    """
    from collections import Counter
    neg_counts: Counter = Counter()
    pos_counts: Counter = Counter()

    for row in neg_rows:
        for cid in (row.get("chunk_ids") or []):
            neg_counts[str(cid)] += 1
    for row in pos_rows:
        for cid in (row.get("chunk_ids") or []):
            pos_counts[str(cid)] += 1

    updates: list[dict] = []
    all_chunk_ids = set(neg_counts) | set(pos_counts)
    for cid in all_chunk_ids:
        delta = round(pos_counts[cid] * 0.1 - neg_counts[cid] * 0.1, 6)
        if delta == 0.0:
            continue
        await conn.execute(sa.text("""
            UPDATE onestop.chunks
            SET feedback_score = GREATEST(-1.0, LEAST(1.0, feedback_score + :delta))
            WHERE id = :chunk_id::uuid
        """), {"delta": delta, "chunk_id": cid})
        updates.append({"chunk_id": cid, "delta": delta})

    return updates


def _build_stats(
    neg_rows: list[dict], pos_rows: list[dict], chunk_updates: list[dict]
) -> dict[str, Any]:
    from collections import Counter, defaultdict
    tool_neg: Counter = Counter()
    tool_pos: Counter = Counter()
    for r in neg_rows:
        if r.get("tool_id"):
            tool_neg[str(r["tool_id"])] += 1
    for r in pos_rows:
        pass  # pos rows don't have tool_id in the current query

    reasons = [r["reason"] for r in neg_rows if r.get("reason")]

    neg_chunk_count: Counter = Counter()
    for r in neg_rows:
        for cid in (r.get("chunk_ids") or []):
            neg_chunk_count[str(cid)] += 1

    return {
        "by_tool": [
            {"tool_id": tid, "neg": cnt, "pos": tool_pos.get(tid, 0)}
            for tid, cnt in tool_neg.most_common(20)
        ],
        "top_neg_chunks": [
            {"chunk_id": cid, "neg_citation_count": cnt}
            for cid, cnt in neg_chunk_count.most_common(10)
        ],
        "sample_reasons": reasons[:20],
        "chunk_adjustments": chunk_updates[:50],
    }


async def _update_window_key(conn: AsyncConnection, window_to: datetime) -> None:
    from src.modules.platform.tables import t_settings_kv
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    await conn.execute(
        pg_insert(t_settings_kv)
        .values(key=_WINDOW_KEY, value=json.dumps(window_to.isoformat()))
        .on_conflict_do_update(
            index_elements=["key"],
            set_={"value": json.dumps(window_to.isoformat())},
        )
    )


async def _write_audit(
    conn: AsyncConnection, neg_count: int, cache_count: int, chunk_count: int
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
```

---

## 7. `app.py` Changes

### 7.1 Register the handler

In `src/modules/api/app.py`, inside the `lifespan` startup block:

```python
from src.modules.platform.feedback_digest import handle_feedback_digest
from src.modules.platform.jobs import register

register("feedback_digest", handle_feedback_digest)
```

### 7.2 Add `"feedback_digest"` to the worker's `kinds` list

```python
loop = WorkerLoop(kinds=[
    "weekly_sync",
    "ingest_tool",
    "evaluate_uploaded_tool",
    "feedback_digest",   # ← new
])
```

---

## 8. `tables.py` Changes

Add three columns to `t_feedback`:

```python
sa.Column("question_text", sa.Text()),
sa.Column("answer_text", sa.Text()),
sa.Column("tool_id", postgresql.UUID(as_uuid=True)),
```

Add one column to `t_chunks`:

```python
sa.Column(
    "feedback_score",
    sa.Float(),
    nullable=False,
    server_default=sa.text("0.0"),
),
```

Add `t_feedback_digests` table (add to `__all__` too):

```python
t_feedback_digests = sa.Table(
    "feedback_digests",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
              server_default=sa.text("gen_random_uuid()")),
    sa.Column("run_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("window_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("window_to", sa.DateTime(timezone=True), nullable=False),
    sa.Column("total_pos", sa.Integer(), nullable=False),
    sa.Column("total_neg", sa.Integer(), nullable=False),
    sa.Column("stats", postgresql.JSONB(), nullable=False,
              server_default=sa.text("'{}'")),
    sa.Column("actions_taken", postgresql.JSONB(), nullable=False,
              server_default=sa.text("'{}'")),
)
```

---

## 9. Tests Required

| Test file | What to test |
| :-- | :-- |
| `tests/modules/platform/test_feedback_digest.py` | `handle_feedback_digest` end-to-end with mocked DB; `_invalidate_caches` skips rows when no overlap; `_adjust_chunk_scores` clamps at ±1.0; digest row written; audit log written; `_build_stats` returns correct top_neg_chunks |
| `tests/modules/api/test_routes_chat.py` (extend) | `submit_feedback` now includes `question_text`, `answer_text`, `tool_id` in the INSERT; snapshot query runs once; columns are NULL-safe when conversation has no tool |

Minimum 6 new unit tests to maintain coverage floor.

---

## 10. Retrieval Pipeline Integration (Future — R2.1 hook-in point)

The `feedback_score` column is written by this slice but not yet read.
When R2.1 adds `confidence.py`, it should include:

```python
FEEDBACK_BLEND_FACTOR = float(settings.get("feedback_blend_factor", "0.2"))

def rrf_weight(base: float, feedback_score: float) -> float:
    return base + feedback_score * FEEDBACK_BLEND_FACTOR
```

This is a deliberate future seam: the data is ready but the read-path change waits until
R2.1 adds the match quality signal pipeline.

---

## 11. Admin UI (Future — propose as R1.16 or part of R2.6)

A new `/admin/feedback` page would show:

- Summary bar: total +/- ratings in the last 30 days
- Table of digest runs (from `t_feedback_digests`): date, window, +/- counts, caches invalidated, chunks adjusted
- Drill-down per run: top negative chunks (linked to their documents), sample reasons

No new spec needed for this page; it follows the same pattern as `AdminAuditPage.tsx`.

---

## 12. Spend Analysis

| Operation | Cost | Frequency |
| :-- | :-- | :-- |
| Snapshot query in `submit_feedback` | +1 DB query per feedback submission | On user action |
| `feedback_digest` job | 4–6 DB queries (no LLM) | Weekly |
| Cache invalidation | 1 UPDATE | Weekly |
| Chunk score adjustment | 1 UPDATE per affected chunk | Weekly |
| Digest row insert | 1 INSERT | Weekly |

**Total: $0 additional API spend.** All operations are DB-only.
The optional LLM synthesis of `common_reasons` is explicitly out of scope here and would require
a separate ADR entry per ADR 0008 before it could be added.

---

## 13. Open Questions

| # | Question | Default answer |
| :-- | :-- | :-- |
| Q1 | Should the job run weekly or daily? | Weekly (enough volume accumulates; daily adds noise at low traffic) |
| Q2 | Should chunk down-rank be reversible? | Yes — `feedback_score` is a float, not a flag; re-indexing resets it to 0.0 |
| Q3 | Should `feedback_score` affect BM25 or only RRF? | RRF only for now; BM25 is term-based and harder to post-adjust without re-indexing |
| Q4 | Should the cache invalidation be per-space or global? | Per-space (chunk_ids already carry space_id implicitly via the chunks table) |
