"""Admin quarantine routes — secret-scanned files blocked from indexing (R1.14).

Endpoints
---------
GET  /api/v1/admin/quarantine
    List quarantine items, newest first; optionally filter to unresolved only.

POST /api/v1/admin/quarantine/{item_id}/resolve
    Mark an item as resolved with a note.  The next sync re-scans the file.
"""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import get_db_conn, require_admin, verify_csrf
from src.modules.platform.audit import record as audit_record
from src.modules.platform.auth import UserRow
from src.modules.platform.tables import t_quarantine_items, t_sources, t_tools

__all__ = ["router_admin_quarantine"]

router_admin_quarantine = APIRouter(prefix="/api/v1/admin/quarantine", tags=["quarantine"])

_LIST_SQL = sa.text(
    """
    SELECT
        q.id,
        q.path,
        q.rule,
        q.line_number,
        q.resolved_at,
        q.resolved_by,
        q.resolution_note,
        q.created_at,
        s.locator  AS source_locator,
        t.name     AS tool_name,
        t.slug     AS tool_slug
    FROM onestop.quarantine_items q
    JOIN onestop.sources s ON s.id = q.source_id
    LEFT JOIN onestop.tools t ON t.id = s.tool_id
    WHERE (:unresolved_only = false OR q.resolved_at IS NULL)
    ORDER BY q.created_at DESC
    LIMIT :limit
    """
)


class ResolveBody(BaseModel):
    """Body for POST /quarantine/{item_id}/resolve."""

    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=1000)


def _fmt(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "path": row["path"],
        "rule": row["rule"],
        "line_number": row["line_number"],
        "resolved_at": row["resolved_at"].isoformat() if row["resolved_at"] else None,
        "resolved_by": str(row["resolved_by"]) if row["resolved_by"] else None,
        "resolution_note": row["resolution_note"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "source_locator": row["source_locator"],
        "tool_name": row["tool_name"],
        "tool_slug": row["tool_slug"],
    }


@router_admin_quarantine.get("")
async def list_quarantine(
    unresolved_only: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, Any]]:
    """List quarantined files, newest first."""
    _ = admin
    result = await conn.execute(
        _LIST_SQL,
        {"unresolved_only": unresolved_only, "limit": min(limit, 500)},
    )
    return [_fmt(row) for row in result.mappings().fetchall()]


@router_admin_quarantine.post(
    "/{item_id}/resolve",
    dependencies=[Depends(verify_csrf)],
)
async def resolve_quarantine_item(
    item_id: uuid.UUID,
    body: ResolveBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Mark a quarantine item as resolved.

    Resolution means the file owner has removed the secret upstream.
    The next sync will re-scan the file and re-index it if clean.
    """
    sel = await conn.execute(
        sa.select(
            t_quarantine_items.c.id,
            t_quarantine_items.c.path,
            t_quarantine_items.c.rule,
            t_quarantine_items.c.line_number,
            t_quarantine_items.c.resolved_at,
            t_quarantine_items.c.resolved_by,
            t_quarantine_items.c.resolution_note,
            t_quarantine_items.c.created_at,
            t_quarantine_items.c.source_id,
        ).where(t_quarantine_items.c.id == item_id)
    )
    row = sel.mappings().fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Quarantine item not found.")
    if row["resolved_at"] is not None:
        raise HTTPException(status_code=422, detail="Item is already resolved.")

    await conn.execute(
        sa.update(t_quarantine_items)
        .where(t_quarantine_items.c.id == item_id)
        .values(
            resolved_at=sa.text("now()"),
            resolved_by=admin.id,
            resolution_note=body.note or None,
        )
    )
    await audit_record(
        conn,
        action="quarantine.resolved",
        target=f"quarantine:{item_id}",
        actor_user_id=admin.id,
        detail={"path": row["path"], "rule": row["rule"], "note": body.note},
    )

    updated = await conn.execute(
        sa.select(
            t_quarantine_items,
            t_sources.c.locator.label("source_locator"),
            t_tools.c.name.label("tool_name"),
            t_tools.c.slug.label("tool_slug"),
        )
        .join(t_sources, t_sources.c.id == t_quarantine_items.c.source_id)
        .outerjoin(t_tools, t_tools.c.id == t_sources.c.tool_id)
        .where(t_quarantine_items.c.id == item_id)
    )
    upd_row = updated.mappings().one()
    return _fmt(upd_row)
