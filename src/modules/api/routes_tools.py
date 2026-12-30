"""Tools list (R1.13) and the tool card that every user can read."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import current_user, get_db_conn
from src.modules.catalog.review import get_card
from src.modules.catalog.schemas import CardState
from src.modules.platform.auth import UserRow
from src.modules.platform.tables import t_documents, t_spaces, t_tools

__all__ = ["router_tools"]

router_tools = APIRouter(prefix="/api/v1", tags=["tools"])


@router_tools.get("/tools")
async def list_tools(
    user: UserRow = Depends(current_user),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, object]]:
    """Return all tools in the internal knowledge space.

    Returns an empty list when the internal space has not been seeded yet.
    Results are ordered alphabetically by name.  ``has_documents`` tells whether the
    chat can find anything for the tool.
    """
    space_result = await conn.execute(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    space_id = space_result.scalar_one_or_none()
    if space_id is None:
        return []
    has_documents = sa.exists().where(  # type: ignore[unreachable]
        t_documents.c.tool_id == t_tools.c.id,
        t_documents.c.current_version_id.is_not(None),
        ~t_documents.c.is_deleted,
        sa.or_(~t_documents.c.restricted, sa.literal(user.role == "admin")),
    )
    result = await conn.execute(
        sa.select(
            t_tools.c.id,
            t_tools.c.name,
            t_tools.c.slug,
            t_tools.c.summary,
            has_documents.label("has_documents"),
        )
        .where(t_tools.c.space_id == space_id)
        .order_by(t_tools.c.name.asc())
    )
    return [
        {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "slug": str(row["slug"]),
            "summary": str(row["summary"]) if row["summary"] is not None else None,
            "has_documents": bool(row["has_documents"]),
        }
        for row in result.mappings()
    ]


@router_tools.get("/tools/{tool_id}/card")
async def read_tool_card(
    tool_id: uuid.UUID,
    user: UserRow = Depends(current_user),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, object]:
    """Return the published tool card with its owner.

    ``card`` is null while no card is published.  ``state`` then says how far it is.
    """
    _ = user
    result = await conn.execute(
        sa.select(t_tools.c.maintainer_email, t_tools.c.author_name, t_tools.c.status)
        .join(t_spaces, t_spaces.c.id == t_tools.c.space_id)
        .where(t_tools.c.id == tool_id, t_spaces.c.slug == "internal")
    )
    tool = result.mappings().fetchone()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    row = await get_card(conn, tool_id)
    published = row is not None and row.state is CardState.PUBLISHED
    return {
        "tool_id": str(tool_id),
        "status": tool["status"],
        "author": tool["author_name"],
        "maintainer": tool["maintainer_email"],
        "state": str(row.state) if row is not None else "none",
        "card": row.card.model_dump() if row is not None and published else None,
    }
