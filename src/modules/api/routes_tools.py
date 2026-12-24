"""Tools listing endpoint (R1.13)."""

from __future__ import annotations

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import current_user, get_db_conn
from src.modules.platform.auth import UserRow
from src.modules.platform.tables import t_spaces, t_tools

__all__ = ["router_tools"]

router_tools = APIRouter(prefix="/api/v1", tags=["tools"])


@router_tools.get("/tools")
async def list_tools(
    user: UserRow = Depends(current_user),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, object]]:
    """Return all tools in the internal knowledge space.

    Returns an empty list when the internal space has not been seeded yet.
    Results are ordered alphabetically by name.
    """
    _ = user  # auth required; role-based access control deferred to R1.11
    space_result = await conn.execute(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    space_id = space_result.scalar_one_or_none()
    if space_id is None:
        return []
    result = await conn.execute(  # type: ignore[unreachable]
        sa.select(t_tools.c.id, t_tools.c.name, t_tools.c.slug, t_tools.c.summary)
        .where(t_tools.c.space_id == space_id)
        .order_by(t_tools.c.name.asc())
    )
    return [
        {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "slug": str(row["slug"]),
            "summary": str(row["summary"]) if row["summary"] is not None else None,
        }
        for row in result.mappings()
    ]
