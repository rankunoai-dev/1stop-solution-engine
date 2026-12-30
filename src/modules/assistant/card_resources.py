"""What the prompt card pipeline knows about the chosen tool.

``load_facts`` reads the approved tool card and the tool's introduction, which is
enough to judge the gap.  ``gather_resources`` then searches the tool's documents for
the problem and the gap, with the same search as the chat.
"""

from __future__ import annotations

import asyncio
import re
import uuid

import sqlalchemy as sa
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.schemas import StrictModel
from src.modules.catalog.review import get_card
from src.modules.catalog.schemas import CardState, ToolCard
from src.modules.platform.tables import t_sources, t_tools
from src.modules.retrieval.confidence import QueryEmbedder
from src.modules.retrieval.hybrid import (
    ChunkMatch,
    RetrievalParams,
    hybrid_search,
    introduction_chunks,
)
from src.modules.retrieval.ranking import (
    RankingWeights,
    ScoredChunk,
    doc_cap,
    merge_matches,
    rank_chunks,
)

__all__ = ["ResourceDoc", "ToolFacts", "ToolResources", "gather_resources", "load_facts"]

_INTRODUCTION_CHUNKS = 4
_SEARCH_CHUNKS = 6
_FILE_RE = re.compile(r"[\w.\-/]*\w\.[A-Za-z]\w{0,5}\b")


class ResourceDoc(StrictModel):
    """One section of the tool's documents."""

    chunk_id: uuid.UUID
    path: str
    section: str
    text: str
    restricted: bool


class ToolFacts(StrictModel):
    """The chosen tool: its approved card and where its files are."""

    tool_id: uuid.UUID
    name: str
    maintainer_email: str | None
    repository: str | None
    folder: str | None
    card: ToolCard
    card_version: int
    introduction: list[ResourceDoc]


class ToolResources(StrictModel):
    """Everything the card writer may use."""

    facts: ToolFacts
    docs: list[ResourceDoc] = Field(default_factory=list)

    @property
    def all_docs(self) -> list[ResourceDoc]:
        """Return the introduction followed by the found sections, each one once."""
        found = {d.chunk_id: d for d in [*self.facts.introduction, *self.docs]}
        return list(found.values())

    @property
    def text(self) -> str:
        """Return all the text that is known about the tool."""
        card = self.facts.card
        return "\n".join(
            [card.how_to_run, *card.entry_points, *(f"{d.path}\n{d.text}" for d in self.all_docs)]
        )

    @property
    def known_files(self) -> set[str]:
        """Return the file names that the tool's documents mention."""
        return set(_FILE_RE.findall(self.text))


def _as_doc(chunk: ChunkMatch | ScoredChunk) -> ResourceDoc:
    return ResourceDoc(
        chunk_id=chunk.chunk_id,
        path=chunk.path,
        section=" > ".join(chunk.heading_path),
        text=chunk.text,
        restricted=chunk.restricted,
    )


async def load_facts(
    conn: AsyncConnection, tool_id: uuid.UUID, *, can_see_restricted: bool
) -> ToolFacts:
    """Read the tool, its published card and its introduction."""
    tool = (
        await conn.execute(
            sa.select(t_tools.c.name, t_tools.c.maintainer_email).where(t_tools.c.id == tool_id)
        )
    ).one()
    sources = await conn.execute(
        sa.select(t_sources.c.locator)
        .where(t_sources.c.tool_id == tool_id, t_sources.c.status == "active")
        .order_by(t_sources.c.created_at)
    )
    places = [dict(row.locator) for row in sources]
    row = await get_card(conn, tool_id)
    published = row is not None and row.state is CardState.PUBLISHED
    introduction = await introduction_chunks(
        conn, tool_id, can_see_restricted=can_see_restricted, limit=_INTRODUCTION_CHUNKS
    )
    return ToolFacts(
        tool_id=tool_id,
        name=tool.name,
        maintainer_email=tool.maintainer_email,
        repository=next((p["repo"] for p in places if p.get("repo")), None),
        folder=next((p["folder"] for p in places if p.get("folder")), None),
        card=row.card if row is not None and published else ToolCard(),
        card_version=row.version if row is not None and published else 0,
        introduction=[_as_doc(c) for c in introduction],
    )


async def gather_resources(
    conn: AsyncConnection,
    embedder: QueryEmbedder,
    space_id: uuid.UUID,
    facts: ToolFacts,
    questions: list[str],
    *,
    can_see_restricted: bool,
) -> ToolResources:
    """Search the documents of the tool for every one of *questions*."""
    vectors = await asyncio.to_thread(embedder.embed, questions)
    matches = merge_matches(
        *[
            await hybrid_search(
                conn,
                RetrievalParams(
                    space_id=space_id,
                    query=question,
                    query_vector=vector,
                    tool_id=facts.tool_id,
                    include_catalog=False,
                    can_see_restricted=can_see_restricted,
                ),
            )
            for question, vector in zip(questions, vectors, strict=True)
        ]
    )
    ranked = rank_chunks(
        matches,
        RankingWeights(),
        scope_tool_id=facts.tool_id,
        per_doc_cap=doc_cap(matches, facts.tool_id, _SEARCH_CHUNKS),
        top_k=_SEARCH_CHUNKS,
    )
    return ToolResources(facts=facts, docs=[_as_doc(c) for c in ranked])
