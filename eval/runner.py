"""Evaluation runner: seeds the fixture corpus, runs queries, computes metrics.

Usage from tests (integration only)::

    space_id, tool_map = await seed_corpus(db_conn)
    queries = load_eval_set("eval/sets/catalog.jsonl")
    result = await run_eval_set(db_conn, queries, space_id, tool_map)
    assert result.recall_at_k >= 0.6

Usage from the CLI::

    python -m eval.run --set catalog --threshold 0.6
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from eval.corpus import DOCUMENTS, TOOLS
from eval.metrics import mrr as _mrr
from eval.metrics import ndcg_at_k as _ndcg
from eval.metrics import percentile
from eval.metrics import recall_at_k as _recall
from src.modules.platform.tables import (
    t_chunks,
    t_document_versions,
    t_documents,
    t_sources,
    t_spaces,
    t_tools,
)
from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search
from src.modules.retrieval.ranking import RankingWeights, rank_chunks

_EMBED_DIM = 384
_DUMMY_VEC = json.dumps([0.001] * _EMBED_DIM)

SETS_DIR = Path(__file__).parent / "sets"

CONFIGS: dict[str, RankingWeights] = {
    "default": RankingWeights(),
    "no-recency": RankingWeights(recency_min=1.0),
    "flat": RankingWeights(
        scope_boost=1.0,
        authoritative_boost=1.0,
        status_note_penalty=1.0,
        superseded_penalty=1.0,
        recency_min=1.0,
    ),
}


@dataclass
class EvalQuery:
    """One query with ground-truth relevant paths."""

    id: str
    query: str
    relevant_paths: list[str]
    tool_slug: str | None = None


@dataclass
class QueryResult:
    """Per-query outcome: hit/miss, rank, and latency."""

    query_id: str
    hit: bool
    rank: int | None
    latency_ms: float


@dataclass
class EvalResult:
    """Aggregated metrics for one eval set run."""

    set_name: str
    config_name: str
    top_k: int
    n_queries: int
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    p95_ms: float
    query_results: list[QueryResult] = field(default_factory=list)


def load_eval_set(path: Path | str) -> list[EvalQuery]:
    """Load an eval set from a JSONL file."""
    queries: list[EvalQuery] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        queries.append(
            EvalQuery(
                id=row["id"],
                query=row["query"],
                relevant_paths=row["relevant_paths"],
                tool_slug=row.get("tool_slug"),
            )
        )
    return queries


async def seed_corpus(conn: AsyncConnection) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Insert the fixture corpus into the DB; return (space_id, {tool_slug: tool_id}).

    Each document becomes one chunk (no real chunker needed for eval fixtures).
    Embeddings are constant dummy vectors — the FTS and trigram branches dominate.
    """
    space_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_spaces).values(id=space_id, slug=f"eval-{space_id.hex[:8]}", name="Eval Space")
    )

    tool_map: dict[str, uuid.UUID] = {}
    for tool in TOOLS:
        tid = uuid.uuid4()
        await conn.execute(
            sa.insert(t_tools).values(
                id=tid,
                space_id=space_id,
                slug=f"{tool.slug}-{tid.hex[:6]}",
                name=tool.name,
            )
        )
        tool_map[tool.slug] = tid

        src_id = uuid.uuid4()
        await conn.execute(
            sa.insert(t_sources).values(id=src_id, space_id=space_id, tool_id=tid, kind="manual")
        )

        for doc in [d for d in DOCUMENTS if d.tool_slug == tool.slug]:
            doc_id = uuid.uuid4()
            ver_id = uuid.uuid4()
            await conn.execute(
                sa.insert(t_documents).values(
                    id=doc_id,
                    space_id=space_id,
                    tool_id=tid,
                    source_id=src_id,
                    path=doc.path,
                    title=doc.title,
                    doc_type=doc.doc_type,
                    authoritative=doc.authoritative,
                    restricted=doc.restricted,
                )
            )
            await conn.execute(
                sa.insert(t_document_versions).values(
                    id=ver_id,
                    document_id=doc_id,
                    revision="eval-v1",
                    content_hash=f"eval-{doc.path}",
                    raw_content=doc.content,
                    byte_size=len(doc.content.encode()),
                )
            )
            await conn.execute(
                sa.update(t_documents)
                .where(t_documents.c.id == doc_id)
                .values(current_version_id=ver_id)
            )
            await conn.execute(
                sa.insert(t_chunks).values(
                    id=uuid.uuid4(),
                    space_id=space_id,
                    tool_id=tid,
                    document_version_id=ver_id,
                    ordinal=0,
                    heading_path=[],
                    text=doc.content,
                    token_count=len(doc.content.split()),
                    doc_type=doc.doc_type,
                    doc_date=doc.doc_date,
                    authoritative=doc.authoritative,
                    restricted=doc.restricted,
                    is_active=True,
                    embedding=_DUMMY_VEC,
                    embedding_model="eval/dummy",
                )
            )

    return space_id, tool_map


async def run_eval_set(
    conn: AsyncConnection,
    queries: list[EvalQuery],
    space_id: uuid.UUID,
    tool_map: dict[str, uuid.UUID],
    *,
    config_name: str = "default",
    set_name: str = "unknown",
    top_k: int = 5,
    query_vector: list[float] | None = None,
) -> EvalResult:
    """Run all queries and return aggregated metrics."""
    if query_vector is None:
        query_vector = [0.001] * _EMBED_DIM

    weights = CONFIGS[config_name]
    query_results: list[QueryResult] = []

    for q in queries:
        tool_id = tool_map.get(q.tool_slug) if q.tool_slug else None
        params = RetrievalParams(
            space_id=space_id,
            query=q.query,
            query_vector=query_vector,
            tool_id=tool_id,
            include_catalog=tool_id is None,
        )

        t0 = time.perf_counter()
        matches = await hybrid_search(conn, params)
        ranked = rank_chunks(matches, weights, scope_tool_id=tool_id, top_k=top_k)
        latency_ms = (time.perf_counter() - t0) * 1000

        returned_paths = {sc.path for sc in ranked}
        relevant_set = set(q.relevant_paths)
        hit = bool(returned_paths & relevant_set)
        rank: int | None = None
        for i, sc in enumerate(ranked, start=1):
            if sc.path in relevant_set:
                rank = i
                break

        query_results.append(QueryResult(query_id=q.id, hit=hit, rank=rank, latency_ms=latency_ms))

    hits = [r.hit for r in query_results]
    ranks = [r.rank for r in query_results]
    latencies = [r.latency_ms for r in query_results]

    return EvalResult(
        set_name=set_name,
        config_name=config_name,
        top_k=top_k,
        n_queries=len(queries),
        recall_at_k=_recall(hits),
        mrr=_mrr(ranks),
        ndcg_at_k=_ndcg(ranks, top_k),
        p95_ms=percentile(latencies, 95),
        query_results=query_results,
    )


def format_report(result: EvalResult) -> str:
    """Human-readable report for one eval result."""
    lines = [
        f"Set: {result.set_name}  Config: {result.config_name}  top_k={result.top_k}",
        f"  n_queries  : {result.n_queries}",
        f"  recall@{result.top_k}  : {result.recall_at_k:.3f}",
        f"  mrr        : {result.mrr:.3f}",
        f"  ndcg@{result.top_k}    : {result.ndcg_at_k:.3f}",
        f"  p95_ms     : {result.p95_ms:.1f}",
    ]
    misses = [r for r in result.query_results if not r.hit]
    lines.append("  Misses:")
    if misses:
        for m in misses:
            lines.append(f"    [{m.query_id}] not in top-{result.top_k}")
    else:
        lines.append("    none")
    return "\n".join(lines)
