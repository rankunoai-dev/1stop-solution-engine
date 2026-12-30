"""What the agent sees when it reads a tool: the approved card and the introduction."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.catalog.review import get_card
from src.modules.catalog.schemas import CardState, ToolCard
from src.modules.platform.tables import t_tools
from src.modules.retrieval.hybrid import ChunkMatch, introduction_chunks

__all__ = ["ToolFacts", "load_facts"]

_INTRODUCTION_CHUNKS = 6


@dataclass(frozen=True)
class ToolFacts:
    """One tool: its published card and the first sections of its documents."""

    tool_id: uuid.UUID
    name: str
    maintainer_email: str | None
    card: ToolCard
    introduction: list[ChunkMatch]


async def load_facts(
    conn: AsyncConnection, tool_id: uuid.UUID, *, can_see_restricted: bool
) -> ToolFacts:
    """Read the tool, its published card and its introduction."""
    tool = (
        await conn.execute(
            sa.select(t_tools.c.name, t_tools.c.maintainer_email).where(t_tools.c.id == tool_id)
        )
    ).one()
    row = await get_card(conn, tool_id)
    published = row is not None and row.state is CardState.PUBLISHED
    introduction = await introduction_chunks(
        conn, tool_id, can_see_restricted=can_see_restricted, limit=_INTRODUCTION_CHUNKS
    )
    return ToolFacts(
        tool_id=tool_id,
        name=tool.name,
        maintainer_email=tool.maintainer_email,
        card=row.card if row is not None and published else ToolCard(),
        introduction=introduction,
    )
