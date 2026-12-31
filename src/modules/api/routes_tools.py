"""Tools listing endpoint (R1.13)."""

from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import current_user, get_db_conn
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
