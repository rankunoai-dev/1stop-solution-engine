"""Unit tests for eval.metrics — all pure functions, no database."""

from __future__ import annotations

import math

import pytest
from eval.metrics import mrr, ndcg_at_k, percentile, recall_at_k

# ---------------------------------------------------------------------------
# recall_at_k
# ---------------------------------------------------------------------------


class TestRecallAtK:
    def test_empty_returns_zero(self) -> None:
        assert recall_at_k([]) == 0.0

    def test_all_hits(self) -> None:
        assert recall_at_k([True, True, True]) == pytest.approx(1.0)

    def test_no_hits(self) -> None:
        assert recall_at_k([False, False, False]) == pytest.approx(0.0)

    def test_half_hits(self) -> None:
        assert recall_at_k([True, False, True, False]) == pytest.approx(0.5)

    def test_single_hit(self) -> None:
        assert recall_at_k([True]) == pytest.approx(1.0)

    def test_single_miss(self) -> None:
        assert recall_at_k([False]) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# mrr
# ---------------------------------------------------------------------------


class TestMRR:
    def test_empty_returns_zero(self) -> None:
        assert mrr([]) == 0.0

    def test_all_none(self) -> None:
        assert mrr([None, None]) == pytest.approx(0.0)

    def test_rank_one_gives_one(self) -> None:
        assert mrr([1]) == pytest.approx(1.0)

    def test_rank_two_gives_half(self) -> None:
        assert mrr([2]) == pytest.approx(0.5)

    def test_average_over_queries(self) -> None:
        # 1/1 + 1/2 = 1.5 / 2 = 0.75
        assert mrr([1, 2]) == pytest.approx(0.75)

    def test_none_counts_as_zero(self) -> None:
        # 1/1 + 0 = 1 / 2 = 0.5
        assert mrr([1, None]) == pytest.approx(0.5)

    def test_all_rank_one(self) -> None:
        assert mrr([1, 1, 1]) == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# ndcg_at_k
# ---------------------------------------------------------------------------


class TestNDCGAtK:
    def test_empty_returns_zero(self) -> None:
        assert ndcg_at_k([], k=5) == 0.0

    def test_rank_one_perfect_score(self) -> None:
        # 1/log2(2) = 1.0; normalized by 1.0
        assert ndcg_at_k([1], k=5) == pytest.approx(1.0)

    def test_rank_two(self) -> None:
        # 1/log2(3) ≈ 0.631
        assert ndcg_at_k([2], k=5) == pytest.approx(1.0 / math.log2(3))

    def test_rank_beyond_k_is_zero(self) -> None:
        assert ndcg_at_k([6], k=5) == pytest.approx(0.0)

    def test_none_is_zero(self) -> None:
        assert ndcg_at_k([None], k=5) == pytest.approx(0.0)

    def test_average_over_queries(self) -> None:
        # query 1: rank=1 → 1.0; query 2: rank=3 → 1/log2(4)=0.5
        expected = (1.0 + 0.5) / 2
        assert ndcg_at_k([1, 3], k=5) == pytest.approx(expected)

    def test_exactly_at_k(self) -> None:
        # rank == k should still count
        assert ndcg_at_k([5], k=5) == pytest.approx(1.0 / math.log2(6))


# ---------------------------------------------------------------------------
# percentile
# ---------------------------------------------------------------------------


class TestPercentile:
    def test_empty_returns_zero(self) -> None:
        assert percentile([], 95) == 0.0

    def test_single_value(self) -> None:
        assert percentile([42.0], 95) == pytest.approx(42.0)

    def test_p50_median(self) -> None:
        # [1, 2, 3, 4, 5] → median = 3
        assert percentile([1.0, 2.0, 3.0, 4.0, 5.0], 50) == pytest.approx(3.0)

    def test_p100_max(self) -> None:
        assert percentile([1.0, 2.0, 3.0], 100) == pytest.approx(3.0)

    def test_p0_min(self) -> None:
        assert percentile([1.0, 2.0, 3.0], 0) == pytest.approx(1.0)

    def test_p95_interpolates(self) -> None:
        # 100 equally spaced values 1..100; p95 should be ~95.05
        vals = [float(i) for i in range(1, 101)]
        result = percentile(vals, 95)
        assert 95.0 <= result <= 96.0

    def test_unsorted_input_still_works(self) -> None:
        assert percentile([5.0, 1.0, 3.0], 50) == pytest.approx(3.0)
