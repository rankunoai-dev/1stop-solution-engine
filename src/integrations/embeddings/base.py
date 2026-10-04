"""Embedder abstraction — Protocol and type aliases (R1.7).

Every embedding adapter must satisfy the ``Embedder`` Protocol.  Callers in
``src.modules`` depend only on this interface, so the underlying model can be
swapped (e.g. fastembed → sentence-transformers, local → API) without touching
any module-layer code.

Typical usage::

    embedder: Embedder = FastEmbedLocal()
    vectors = embedder.embed(["How do I install 1Stop?", "What is a tool card?"])
    # vectors is a list of list[float], one per input text.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

__all__ = ["Embedder", "Vector"]

# A single embedding vector — a plain Python list of floats so it can be
# serialised directly to JSON or passed to pgvector without conversion.
Vector = list[float]


@runtime_checkable
class Embedder(Protocol):
    """Structural interface every embedding adapter must satisfy.

    The ``model_name`` property is stored on each ``chunks`` row so that a
    re-indexing run can detect when a document was embedded with an older model
    and needs to be re-embedded.
    """

    @property
    def model_name(self) -> str:
        """Return the canonical model identifier (e.g. ``"BAAI/bge-small-en-v1.5"``)."""
        ...

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        """Return one dense vector per input text.

        Args:
            texts: Strings to embed.  May be documents or query strings; the
                BGE-small model uses the same representation for both.

        Returns:
            A list of ``list[float]`` of the same length as *texts*, in the
            same order.  Each vector has ``len == 384`` for the default model.

        Raises:
            IntegrationError: on any model-level failure (out-of-memory, disk
                read error, corrupt weights, …).
        """
        ...
