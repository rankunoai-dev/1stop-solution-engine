"""Tests for src.integrations.embeddings.base — Protocol and type aliases."""

from __future__ import annotations

from collections.abc import Sequence

from src.integrations.embeddings.base import Embedder, Vector

# ---------------------------------------------------------------------------
# Concrete implementation used for Protocol tests
# ---------------------------------------------------------------------------


class _ConcreteEmbedder:
    """Minimal struct that satisfies Embedder for structural typing tests."""

    @property
    def model_name(self) -> str:
        return "fake/test-model"

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        return [[0.0] * 384 for _ in texts]


# ---------------------------------------------------------------------------
# Protocol satisfaction tests
# ---------------------------------------------------------------------------


class TestEmbedderProtocol:
    def test_concrete_satisfies_protocol(self):
        embedder = _ConcreteEmbedder()
        assert isinstance(embedder, Embedder)

    def test_missing_embed_does_not_satisfy(self):
        class _NoEmbed:
            @property
            def model_name(self) -> str:
                return "x"

        assert not isinstance(_NoEmbed(), Embedder)

    def test_missing_model_name_does_not_satisfy(self):
        class _NoModelName:
            def embed(self, texts: Sequence[str]) -> list[Vector]:
                return []

        assert not isinstance(_NoModelName(), Embedder)

    def test_empty_class_does_not_satisfy(self):
        assert not isinstance(object(), Embedder)

    def test_protocol_is_runtime_checkable(self):
        # isinstance on a non-runtime-checkable Protocol raises TypeError.
        # Calling this without error proves the decorator is active.
        class _Empty:
            pass

        result = isinstance(_Empty(), Embedder)
        assert result is False


# ---------------------------------------------------------------------------
# Vector type alias
# ---------------------------------------------------------------------------


def test_vector_is_list_of_float():
    vec: Vector = [0.1, 0.2, 0.3]
    assert isinstance(vec, list)
    assert all(isinstance(v, float) for v in vec)


def test_concrete_embed_returns_correct_shape():
    embedder = _ConcreteEmbedder()
    result = embedder.embed(["hello", "world"])
    assert len(result) == 2
    assert all(len(v) == 384 for v in result)


def test_concrete_embed_empty_input():
    embedder = _ConcreteEmbedder()
    result = embedder.embed([])
    assert result == []


def test_model_name_is_string():
    embedder = _ConcreteEmbedder()
    assert isinstance(embedder.model_name, str)
    assert embedder.model_name == "fake/test-model"
