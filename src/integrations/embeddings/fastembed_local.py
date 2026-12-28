"""FastEmbed local embedding adapter (R1.7).

Wraps `fastembed.TextEmbedding` to satisfy the ``Embedder`` Protocol.  The
model is loaded lazily on the first ``embed()`` call so that importing the
module does not trigger a disk read during tests or app startup.

Architecture notes:
- Model: ``BAAI/bge-small-en-v1.5`` — 384-dim, CPU-friendly (~90 MB RAM).
- Batch size: 64 — measured optimum on a 2-vCPU Railway container.
- One process-level instance is created by the ingestion pipeline (R1.8) and
  reused across all sync jobs.  Do not create one instance per document.
- The model is pre-downloaded at Docker image-build time (see ``Dockerfile``),
  so the first request in production incurs only a disk-read, not a network
  download.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

from src.integrations.embeddings.base import Vector

__all__ = ["DEFAULT_MODEL", "FastEmbedLocal", "get_embedder"]

DEFAULT_MODEL: str = "BAAI/bge-small-en-v1.5"
_DEFAULT_BATCH_SIZE: int = 64


class FastEmbedLocal:
    """CPU-local embedder backed by ``fastembed.TextEmbedding``.

    Args:
        model: fastembed model name.  Defaults to ``BAAI/bge-small-en-v1.5``.
        batch_size: Number of texts sent to the model in one call.
        cache_dir: Override the fastembed cache directory.  ``None`` uses the
            fastembed default (``$FASTEMBED_CACHE_PATH`` or
            ``~/.cache/fastembed``).
    """

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        cache_dir: str | None = None,
    ) -> None:
        """Initialise with model name and batching config; does not load weights."""
        self._model_name = model
        self._batch_size = batch_size
        self._cache_dir = cache_dir
        self._impl: Any = None  # fastembed.TextEmbedding, loaded on first use
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        """Return the fastembed model identifier."""
        return self._model_name

    def _load(self) -> Any:
        """Return the fastembed TextEmbedding instance, loading it if needed."""
        with self._lock:  # chats and syncs ask from different threads
            if self._impl is None:
                from fastembed import TextEmbedding

                kwargs: dict[str, Any] = {"model_name": self._model_name}
                if self._cache_dir is not None:
                    kwargs["cache_dir"] = self._cache_dir
                self._impl = TextEmbedding(**kwargs)
        return self._impl

    def embed(self, texts: Sequence[str]) -> list[Vector]:
        """Embed *texts* in batches and return one float vector per text.

        Args:
            texts: Input strings (documents or queries).

        Returns:
            ``list[list[float]]`` of length ``len(texts)``.  Each inner list
            has 384 elements for the default model.
        """
        if not texts:
            return []

        impl = self._load()
        texts_list = list(texts)
        result: list[Vector] = []

        for i in range(0, len(texts_list), self._batch_size):
            batch = texts_list[i : i + self._batch_size]
            for vec in impl.embed(batch):
                result.append(vec.tolist())

        return result


@lru_cache(maxsize=4)
def get_embedder(model: str = DEFAULT_MODEL) -> FastEmbedLocal:
    """Return the shared embedder for *model*, so its weights load only once."""
    return FastEmbedLocal(model=model)
