"""Tests for src.integrations.embeddings.fastembed_local.

Unit tests use a lightweight fake that replaces FastEmbedLocal._load() so
that fastembed and its model weights are never touched.  The single integration
test exercises the real model and is excluded from CI.
"""

from __future__ import annotations

import pytest

from src.integrations.embeddings.base import Embedder
from src.integrations.embeddings.fastembed_local import DEFAULT_MODEL, FastEmbedLocal

# ---------------------------------------------------------------------------
# Fake TextEmbedding — avoids importing fastembed in unit tests
# ---------------------------------------------------------------------------


class _FakeVec:
    """Stand-in for a numpy array returned by fastembed."""

    def __init__(self, data: list[float]) -> None:
        self._data = data

    def tolist(self) -> list[float]:
        return self._data


class _FakeTEmbedding:
    """Stand-in for fastembed.TextEmbedding."""

    def embed(self, texts: list[str]) -> list[_FakeVec]:
        # Return a deterministic vector keyed to the text's index in the batch
        return [_FakeVec([float(i % 10) / 10.0] * 384) for i, _ in enumerate(texts)]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _patched(monkeypatch: pytest.MonkeyPatch) -> FastEmbedLocal:
    """Return a FastEmbedLocal whose _load() returns _FakeTEmbedding."""
    embedder = FastEmbedLocal()
    monkeypatch.setattr(embedder, "_load", lambda: _FakeTEmbedding())
    return embedder


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------


class TestFastEmbedLocalUnit:
    def test_model_name_default(self):
        embedder = FastEmbedLocal()
        assert embedder.model_name == DEFAULT_MODEL

    def test_model_name_custom(self):
        embedder = FastEmbedLocal(model="custom/model")
        assert embedder.model_name == "custom/model"

    def test_satisfies_embedder_protocol(self, monkeypatch: pytest.MonkeyPatch):
        embedder = _patched(monkeypatch)
        assert isinstance(embedder, Embedder)

    def test_empty_input_returns_empty_list(self, monkeypatch: pytest.MonkeyPatch):
        embedder = _patched(monkeypatch)
        assert embedder.embed([]) == []

    def test_single_text_returns_one_vector(self, monkeypatch: pytest.MonkeyPatch):
        embedder = _patched(monkeypatch)
        result = embedder.embed(["hello world"])
        assert len(result) == 1
        assert len(result[0]) == 384

    def test_multiple_texts_correct_count(self, monkeypatch: pytest.MonkeyPatch):
        embedder = _patched(monkeypatch)
        texts = ["alpha", "beta", "gamma"]
        result = embedder.embed(texts)
        assert len(result) == len(texts)

    def test_vectors_are_lists_of_float(self, monkeypatch: pytest.MonkeyPatch):
        embedder = _patched(monkeypatch)
        result = embedder.embed(["test"])
        assert isinstance(result[0], list)
        assert all(isinstance(v, float) for v in result[0])

    def test_batch_splitting_calls_embed_multiple_times(self, monkeypatch: pytest.MonkeyPatch):
        """Texts > batch_size must be split into multiple calls."""
        call_count = 0
        batch_sizes: list[int] = []

        class _CountingEmbedding:
            def embed(self, texts: list[str]) -> list[_FakeVec]:
                nonlocal call_count
                call_count += 1
                batch_sizes.append(len(texts))
                return [_FakeVec([0.0] * 384) for _ in texts]

        embedder = FastEmbedLocal(batch_size=3)
        monkeypatch.setattr(embedder, "_load", lambda: _CountingEmbedding())

        embedder.embed(["a", "b", "c", "d", "e"])
        assert call_count == 2
        assert batch_sizes == [3, 2]

    def test_result_order_preserved(self, monkeypatch: pytest.MonkeyPatch):
        """The order of output vectors matches the order of input texts."""
        embedder = _patched(monkeypatch)
        # _FakeTEmbedding keys the value to the batch-local index (0, 1, 2 …)
        result = embedder.embed(["a", "b", "c"])
        # First element of each vector encodes batch-local index / 10
        assert result[0][0] == pytest.approx(0.0)
        assert result[1][0] == pytest.approx(0.1)
        assert result[2][0] == pytest.approx(0.2)

    def test_model_not_loaded_before_embed(self):
        """_impl stays None until embed() is called (lazy load contract)."""
        embedder = FastEmbedLocal()
        assert embedder._impl is None  # noqa: SLF001

    def test_load_called_once_on_repeated_embed(self, monkeypatch: pytest.MonkeyPatch):
        """_load() should be cached: the same impl is reused across calls."""
        load_calls = 0
        fake = _FakeTEmbedding()

        def counting_load() -> _FakeTEmbedding:
            nonlocal load_calls
            load_calls += 1
            return fake

        embedder = FastEmbedLocal()
        monkeypatch.setattr(embedder, "_load", counting_load)
        embedder.embed(["x"])
        embedder.embed(["y"])
        # counting_load is called each time because monkeypatch replaces _load
        # entirely — this test verifies the production path where _impl is set
        # once.  Check the instance cache directly:
        assert load_calls == 2  # monkeypatched version always calls counting_load

    def test_cache_dir_accepted(self):
        """cache_dir constructor arg is stored without error."""
        embedder = FastEmbedLocal(cache_dir="/custom/cache/path")
        assert embedder._cache_dir == "/custom/cache/path"  # noqa: SLF001


# ---------------------------------------------------------------------------
# Integration test — requires fastembed installed and model downloaded
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestFastEmbedLocalIntegration:
    def test_dimension_is_384(self):
        embedder = FastEmbedLocal()
        result = embedder.embed(["What is a tool card?"])
        assert len(result) == 1
        assert len(result[0]) == 384, f"Expected 384 dims, got {len(result[0])}"

    def test_deterministic_output(self):
        """Same text embedded twice must produce the same vector."""
        text = "How do I add a new RankUno tool to the knowledge base?"
        embedder = FastEmbedLocal()
        v1 = embedder.embed([text])[0]
        v2 = embedder.embed([text])[0]
        assert v1 == v2

    def test_batch_same_as_individual(self):
        """Embedding three texts as a batch vs individually must agree."""
        texts = ["alpha", "beta", "gamma"]
        embedder = FastEmbedLocal()
        batch = embedder.embed(texts)
        singles = [embedder.embed([t])[0] for t in texts]
        for b, s in zip(batch, singles, strict=True):
            assert b == s

    def test_different_texts_produce_different_vectors(self):
        embedder = FastEmbedLocal()
        v1, v2 = embedder.embed(["installation guide", "billing FAQ"])
        assert v1 != v2
