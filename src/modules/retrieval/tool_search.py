"""Which tools are worth a closer look for a list of needs.

The search only collects candidates.  Whether a tool really helps is decided later by
the needs judge, because shared words say little: "do not remove duplicate rows" has
the same words as the job it forbids.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search

__all__ = ["MAX_CANDIDATES", "QueryEmbedder", "find_tools"]

MAX_CANDIDATES = 4


class QueryEmbedder(Protocol):
    """The part of an embedding model that this module needs."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per text."""
        ...


async def find_tools(
    conn: AsyncConnection,
    embedder: QueryEmbedder,
    space_id: uuid.UUID,
    needs: list[str],
    *,
    can_see_restricted: bool = False,
) -> list[uuid.UUID]:
    """Return up to ``MAX_CANDIDATES`` tools, taking turns between the needs.

    Every need gets its best tool in before any need gets its second one, so a need
    with many hits cannot push out the only tool for another need.
    """
    vectors = await asyncio.to_thread(embedder.embed, needs)
    per_need: list[list[uuid.UUID]] = []
    for need, vector in zip(needs, vectors, strict=True):
        found = await hybrid_search(
            conn,
            RetrievalParams(
                space_id=space_id,
                query=need,
                query_vector=vector,
                can_see_restricted=can_see_restricted,
            ),
        )
        ranked = sorted(found, key=lambda m: m.rrf_score, reverse=True)
        per_need.append(list(dict.fromkeys(m.tool_id for m in ranked)))
    longest = max((len(tools) for tools in per_need), default=0)
    in_turns = [tools[n] for n in range(longest) for tools in per_need if n < len(tools)]
    return list(dict.fromkeys(in_turns))[:MAX_CANDIDATES]
