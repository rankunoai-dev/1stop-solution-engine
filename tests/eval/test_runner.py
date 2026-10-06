"""Integration tests for the evaluation harness (R1.10).

Requires a running Postgres test database (docker compose up -d db).
All tests are marked ``integration`` and excluded from the CI unit-test run.

The eval regression thresholds here use dummy (constant) embeddings, so the
vector branch contributes noise rather than signal. Recall is driven entirely
by full-text search (FTS) and trigram tool-name matching. Thresholds are set
conservatively (0.6) to pass even when a small number of FTS queries miss due
to stop-word dropping or stemming edge cases.

To run with real embeddings (produces higher recall):
    pytest tests/eval/ -m integration --real-embeddings
"""

from __future__ import annotations

import pytest
from eval.runner import (
    CONFIGS,
    SETS_DIR,
    QueryResult,
    format_report,
    load_eval_set,
    run_eval_set,
    seed_corpus,
)
from sqlalchemy.ext.asyncio import AsyncConnection

_CATALOG_PATH = SETS_DIR / "catalog.jsonl"
_IN_TOOL_PATH = SETS_DIR / "in_tool.jsonl"


# ---------------------------------------------------------------------------
# load_eval_set (no DB)
# ---------------------------------------------------------------------------


class TestLoadEvalSet:
    def test_catalog_loads_ten_queries(self) -> None:
        queries = load_eval_set(_CATALOG_PATH)
        assert len(queries) == 10

    def test_in_tool_loads_five_queries(self) -> None:
        queries = load_eval_set(_IN_TOOL_PATH)
        assert len(queries) == 5

    def test_catalog_queries_have_no_tool_slug(self) -> None:
        queries = load_eval_set(_CATALOG_PATH)
        assert all(q.tool_slug is None for q in queries)

    def test_in_tool_queries_have_tool_slug(self) -> None:
        queries = load_eval_set(_IN_TOOL_PATH)
        assert all(q.tool_slug is not None for q in queries)

    def test_ids_unique(self) -> None:
        cat = load_eval_set(_CATALOG_PATH)
        itool = load_eval_set(_IN_TOOL_PATH)
        ids = [q.id for q in cat + itool]
        assert len(ids) == len(set(ids))

    def test_relevant_paths_nonempty(self) -> None:
        for q in load_eval_set(_CATALOG_PATH):
            assert len(q.relevant_paths) >= 1

    def test_in_tool_tool_slugs_are_known(self) -> None:
        from eval.corpus import TOOLS

        known = {t.slug for t in TOOLS}
        for q in load_eval_set(_IN_TOOL_PATH):
            assert q.tool_slug in known


# ---------------------------------------------------------------------------
# CONFIGS (no DB)
# ---------------------------------------------------------------------------


class TestConfigs:
    def test_default_exists(self) -> None:
        from src.modules.retrieval.ranking import RankingWeights

        assert isinstance(CONFIGS["default"], RankingWeights)

    def test_no_recency_disables_decay(self) -> None:
        assert CONFIGS["no-recency"].recency_min == 1.0

    def test_flat_disables_all_multipliers(self) -> None:
        w = CONFIGS["flat"]
        assert w.scope_boost == 1.0
        assert w.authoritative_boost == 1.0
        assert w.superseded_penalty == 1.0
        assert w.recency_min == 1.0


# ---------------------------------------------------------------------------
# format_report (no DB)
# ---------------------------------------------------------------------------


class TestFormatReport:
    def _make_result(self) -> object:
        from eval.runner import EvalResult

        return EvalResult(
            set_name="catalog",
            config_name="default",
            top_k=5,
            n_queries=3,
            recall_at_k=0.667,
            mrr=0.5,
            ndcg_at_k=0.5,
            p95_ms=42.1,
            query_results=[
                QueryResult(query_id="q1", hit=True, rank=1, latency_ms=10.0),
                QueryResult(query_id="q2", hit=True, rank=2, latency_ms=12.0),
                QueryResult(query_id="q3", hit=False, rank=None, latency_ms=8.0),
            ],
        )

    def test_contains_set_name(self) -> None:
        report = format_report(self._make_result())  # type: ignore[arg-type]
        assert "catalog" in report

    def test_shows_recall(self) -> None:
        assert "0.667" in format_report(self._make_result())  # type: ignore[arg-type]

    def test_shows_miss(self) -> None:
        assert "q3" in format_report(self._make_result())  # type: ignore[arg-type]

    def test_all_hits_shows_none(self) -> None:
        from eval.runner import EvalResult

        result = EvalResult(
            set_name="x",
            config_name="default",
            top_k=5,
            n_queries=1,
            recall_at_k=1.0,
            mrr=1.0,
            ndcg_at_k=1.0,
            p95_ms=5.0,
            query_results=[QueryResult(query_id="q1", hit=True, rank=1, latency_ms=5.0)],
        )
        assert "none" in format_report(result)


# ---------------------------------------------------------------------------
# Integration: full pipeline
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestEvalHarness:
    async def test_seed_corpus_creates_expected_tool_count(self, db_conn: AsyncConnection) -> None:
        from eval.corpus import TOOLS

        _, tool_map = await seed_corpus(db_conn)
        assert len(tool_map) == len(TOOLS)

    async def test_seed_corpus_creates_expected_doc_count(self, db_conn: AsyncConnection) -> None:
        import sqlalchemy as sa
        from eval.corpus import DOCUMENTS

        from src.modules.platform.tables import t_documents

        space_id, _ = await seed_corpus(db_conn)
        row = await db_conn.execute(
            sa.select(sa.func.count()).where(t_documents.c.space_id == space_id)
        )
        assert row.scalar() == len(DOCUMENTS)

    async def test_catalog_recall_meets_threshold(self, db_conn: AsyncConnection) -> None:
        space_id, tool_map = await seed_corpus(db_conn)
        queries = load_eval_set(_CATALOG_PATH)
        result = await run_eval_set(db_conn, queries, space_id, tool_map, set_name="catalog")
        print(format_report(result))  # noqa: T201
        assert result.recall_at_k >= 0.6, (
            f"Catalog recall@5={result.recall_at_k:.3f} dropped below 0.6 regression gate.\n"
            f"{format_report(result)}"
        )

    async def test_catalog_mrr_positive(self, db_conn: AsyncConnection) -> None:
        space_id, tool_map = await seed_corpus(db_conn)
        queries = load_eval_set(_CATALOG_PATH)
        result = await run_eval_set(db_conn, queries, space_id, tool_map, set_name="catalog")
        assert result.mrr > 0.0

    async def test_in_tool_recall_meets_threshold(self, db_conn: AsyncConnection) -> None:
        space_id, tool_map = await seed_corpus(db_conn)
        queries = load_eval_set(_IN_TOOL_PATH)
        result = await run_eval_set(db_conn, queries, space_id, tool_map, set_name="in_tool")
        print(format_report(result))  # noqa: T201
        assert result.recall_at_k >= 0.6, (
            f"In-tool recall@5={result.recall_at_k:.3f} dropped below 0.6 regression gate.\n"
            f"{format_report(result)}"
        )

    async def test_result_fields_populated(self, db_conn: AsyncConnection) -> None:
        space_id, tool_map = await seed_corpus(db_conn)
        queries = load_eval_set(_IN_TOOL_PATH)
        result = await run_eval_set(db_conn, queries, space_id, tool_map, set_name="in_tool")
        assert result.n_queries == 5
        assert result.top_k == 5
        assert len(result.query_results) == 5
        assert result.p95_ms > 0.0

    async def test_config_no_recency_same_hits(self, db_conn: AsyncConnection) -> None:
        space_id, tool_map = await seed_corpus(db_conn)
        queries = load_eval_set(_CATALOG_PATH)
        default = await run_eval_set(db_conn, queries, space_id, tool_map, config_name="default")
        no_rec = await run_eval_set(db_conn, queries, space_id, tool_map, config_name="no-recency")
        # Recall (hit/no-hit) is insensitive to recency weights on the fixture corpus.
        assert default.recall_at_k == no_rec.recall_at_k

    async def test_space_isolation(self, db_conn: AsyncConnection) -> None:
        """Each seed_corpus call creates an independent space; no cross-contamination."""
        sid1, tm1 = await seed_corpus(db_conn)
        sid2, tm2 = await seed_corpus(db_conn)
        assert sid1 != sid2
        for slug in tm1:
            assert tm1[slug] != tm2[slug]
