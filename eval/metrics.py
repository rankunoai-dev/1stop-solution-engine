"""Retrieval quality metrics — all pure functions, no I/O.

Metrics
-------
recall_at_k : fraction of queries with ≥1 relevant result in top-K
mrr         : Mean Reciprocal Rank
ndcg_at_k   : nDCG@K with binary relevance (one relevant doc per query)
percentile  : p-th percentile via linear interpolation
"""

from __future__ import annotations

import math


def recall_at_k(hits: list[bool]) -> float:
    """Fraction of queries that found ≥1 relevant result in top-K."""
    if not hits:
        return 0.0
    return sum(hits) / len(hits)


def mrr(ranks: list[int | None]) -> float:
    """Mean Reciprocal Rank.

    ranks[i] is the 1-based position of the first relevant result for
    query i, or None if no relevant result appeared.
    """
    if not ranks:
        return 0.0
    return sum(1.0 / r for r in ranks if r is not None) / len(ranks)


def ndcg_at_k(ranks: list[int | None], k: int) -> float:
    """nDCG@K with binary relevance and one relevant document per query.

    Ideal DCG = 1 / log2(2) = 1.0 (relevant doc at rank 1).
    Actual DCG = 1 / log2(rank + 1) when rank <= k, else 0.
    nDCG = DCG / ideal = 1 / log2(rank + 1) when rank <= k.
    """
    if not ranks:
        return 0.0

    def _score(r: int | None) -> float:
        if r is None or r > k:
            return 0.0
        return 1.0 / math.log2(r + 1)

    return sum(_score(r) for r in ranks) / len(ranks)


def percentile(values: list[float], pct: float) -> float:
    """p-th percentile of values using linear interpolation (numpy default)."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)
