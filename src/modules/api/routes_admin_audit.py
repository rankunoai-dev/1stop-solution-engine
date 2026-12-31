"""Admin audit-log routes — append-only system event history (R1.14).

Endpoints
---------
GET /api/v1/admin/audit
    Page through the audit log, newest first.
    Optional filters: ``action`` prefix, ``actor_user_id``, ``limit``.
"""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.deps import get_db_conn, require_admin
from src.modules.platform.auth import UserRow

__all__ = ["router_admin_audit"]

router_admin_audit = APIRouter(prefix="/api/v1/admin/audit", tags=["audit"])

_LIST_SQL = sa.text(
    """
    SELECT
        a.id,
        a.at,
        a.actor_user_id,
        a.action,
        a.target,
        a.detail,
        u.email        AS actor_email,
        u.display_name AS actor_name
    FROM onestop.audit_log a
    LEFT JOIN onestop.users u ON u.id = a.actor_user_id
    WHERE
        (CAST(:action_prefix AS text) IS NULL
         OR a.action LIKE CAST(:action_prefix AS text) || '%' ESCAPE '\\')
        AND (CAST(:actor_id AS uuid) IS NULL OR a.actor_user_id = CAST(:actor_id AS uuid))
    ORDER BY a.id DESC
    LIMIT :limit
    """
)


def _escape_like_prefix(prefix: str) -> str:
    """Escape SQL LIKE wildcard characters in a user-supplied prefix."""
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router_admin_audit.get("")
async def list_audit(
    action: str | None = None,
    actor_user_id: uuid.UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, Any]]:
    """Return a page of audit-log rows, newest first.

    Args:
        action: Optional action prefix filter (e.g. ``"login"`` matches
            ``"login.code_verified"``).
        actor_user_id: Optional UUID to filter by actor.
        limit: Max rows returned (1–500).
        admin: Admin-only endpoint.
        conn: Database connection.
    """
    _ = admin
    action_prefix = _escape_like_prefix(action) if action is not None else None
    result = await conn.execute(
        _LIST_SQL,
        {
            "action_prefix": action_prefix,
            "actor_id": str(actor_user_id) if actor_user_id is not None else None,
            "limit": min(limit, 500),
        },
    )
    return [
        {
            "id": int(row["id"]),
            "at": row["at"].isoformat() if row["at"] else None,
            "actor_user_id": str(row["actor_user_id"]) if row["actor_user_id"] else None,
            "actor_email": row["actor_email"],
            "actor_name": row["actor_name"],
            "action": row["action"],
            "target": row["target"],
            "detail": dict(row["detail"]) if row["detail"] else {},
        }
        for row in result.mappings().fetchall()
    ]
