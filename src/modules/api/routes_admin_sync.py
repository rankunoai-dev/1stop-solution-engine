"""Admin routes for tools, their sources and syncs (R1.8).

Endpoints
---------
GET  /api/v1/admin/sync
    List all sources with their last-synced status.

POST /api/v1/admin/sync
    Enqueue a sync job for every active source.

POST /api/v1/admin/sync/{source_id}
    Enqueue a sync job for one specific source.

POST /api/v1/admin/tools
    Add one tool.

POST /api/v1/admin/tools/import
    Add or update many tools from a CSV file.

POST /api/v1/admin/sources
    Link a GitHub repository or a Google Drive folder to a tool.
"""

from __future__ import annotations

import uuid
from typing import Any, Self

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.gdrive.folder import parse_drive_folder
from src.integrations.gdrive.registry import parse_github_repo, slugify_tool_name
from src.modules.api.deps import get_db_conn, require_admin, verify_csrf
from src.modules.ingestion.registry_sync import enqueue_registry_sync, import_registry_csv
from src.modules.ingestion.sync import SYNCABLE_SOURCE_KINDS, enqueue_sync_source
from src.modules.platform.audit import record as audit_record
from src.modules.platform.auth import UserRow
from src.modules.platform.tables import t_sources, t_spaces, t_tools

__all__ = ["router_admin_sync"]

router_admin_sync = APIRouter(prefix="/api/v1/admin", tags=["admin"])


class SourceStatus(BaseModel):
    """Single-source status item returned by GET /admin/sync."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    tool_id: uuid.UUID | None
    tool_name: str | None
    kind: str
    locator: dict[str, Any]
    status: str
    status_detail: str | None
    last_revision: str | None
    last_synced_at: str | None


class SyncEnqueuedResponse(BaseModel):
    """Response for enqueue endpoints."""

    model_config = ConfigDict(extra="forbid")

    enqueued: int
    job_ids: list[uuid.UUID]


class CreateToolBody(BaseModel):
    """Body for POST /admin/tools."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=100)
    summary: str | None = Field(default=None, max_length=2000)


class ToolCreated(BaseModel):
    """A new tool, in the same form as GET /tools."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    name: str
    slug: str
    summary: str | None


class ImportToolsBody(BaseModel):
    """Body for POST /admin/tools/import."""

    model_config = ConfigDict(extra="forbid")

    csv: str = Field(min_length=1, max_length=1_000_000)


class ImportToolsResponse(BaseModel):
    """What an import changed, and what it could not use."""

    model_config = ConfigDict(extra="forbid")

    tools: int
    syncs_started: int
    issues: list[str]


class CreateSourceBody(BaseModel):
    """Body for POST /admin/sources: give either ``repo`` or ``drive_folder``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    tool_id: uuid.UUID
    repo: str | None = Field(default=None, min_length=1, max_length=300)
    branch: str = Field(default="main", pattern=r"^[A-Za-z0-9._/-]+$", max_length=200)
    drive_folder: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if (self.repo is None) == (self.drive_folder is None):
            raise ValueError("Give either repo or drive_folder")
        return self


@router_admin_sync.get("/sync", response_model=list[SourceStatus])
async def list_sync_status(
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> list[dict[str, Any]]:
    """Return all sources with their last-sync timestamps."""
    _ = admin
    result = await conn.execute(
        sa.select(
            t_sources.c.id,
            t_sources.c.tool_id,
            t_tools.c.name.label("tool_name"),
            t_sources.c.kind,
            t_sources.c.locator,
            t_sources.c.status,
            t_sources.c.status_detail,
            t_sources.c.last_revision,
            t_sources.c.last_synced_at,
        )
        .select_from(t_sources.outerjoin(t_tools, t_tools.c.id == t_sources.c.tool_id))
        .order_by(t_sources.c.created_at)
    )
    return [
        {
            **row._mapping,
            "locator": row._mapping["locator"] or {},
            "last_synced_at": (
                row._mapping["last_synced_at"].isoformat()
                if row._mapping["last_synced_at"] is not None
                else None
            ),
        }
        for row in result
    ]


@router_admin_sync.post(
    "/sync",
    response_model=SyncEnqueuedResponse,
    dependencies=[Depends(verify_csrf)],
)
async def trigger_sync_all(
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Enqueue sync jobs for every active source and the Drive registry."""
    result = await conn.execute(
        sa.select(t_sources.c.id).where(
            t_sources.c.status == "active",
            t_sources.c.kind.in_(SYNCABLE_SOURCE_KINDS),
        )
    )
    source_ids = [row._mapping["id"] for row in result]
    job_ids = [await enqueue_sync_source(conn, sid) for sid in source_ids]
    registry_job = await enqueue_registry_sync(conn)
    if registry_job is not None:
        job_ids.append(registry_job)
    await audit_record(
        conn,
        action="sync.requested",
        target="sources:all",
        actor_user_id=admin.id,
        detail={"jobs": len(job_ids)},
    )
    return {"enqueued": len(job_ids), "job_ids": job_ids}


@router_admin_sync.post(
    "/sync/{source_id}",
    response_model=SyncEnqueuedResponse,
    dependencies=[Depends(verify_csrf)],
)
async def trigger_sync_one(
    source_id: uuid.UUID,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Enqueue a sync job for a single source."""
    kind: Any = (
        await conn.execute(sa.select(t_sources.c.kind).where(t_sources.c.id == source_id))
    ).scalar_one_or_none()
    if kind is None:
        raise HTTPException(status_code=404, detail="Source not found")
    if kind == "drive_registry":
        registry_job = await enqueue_registry_sync(conn)
        if registry_job is None:
            raise HTTPException(status_code=409, detail="Google Drive is not set up on this server")
        job_id = registry_job
    elif kind in SYNCABLE_SOURCE_KINDS:
        job_id = await enqueue_sync_source(conn, source_id)
    else:
        raise HTTPException(status_code=409, detail=f"Sources of kind '{kind}' cannot be synced")
    await audit_record(
        conn, action="sync.requested", target=f"source:{source_id}", actor_user_id=admin.id
    )
    return {"enqueued": 1, "job_ids": [job_id]}


@router_admin_sync.post(
    "/tools", response_model=ToolCreated, status_code=201, dependencies=[Depends(verify_csrf)]
)
async def create_tool(
    body: CreateToolBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Add one tool to the internal space."""
    slug = body.slug or slugify_tool_name(body.name)
    space_id = sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal").scalar_subquery()
    created = await conn.execute(
        pg_insert(t_tools)
        .values(space_id=space_id, slug=slug, name=body.name, summary=body.summary or None)
        .on_conflict_do_nothing(index_elements=["slug"])
        .returning(t_tools.c.id, t_tools.c.name, t_tools.c.slug, t_tools.c.summary)
    )
    tool = created.mappings().fetchone()
    if tool is None:
        raise HTTPException(status_code=409, detail=f"A tool called '{slug}' already exists")
    await audit_record(conn, action="tool.created", target=f"tool:{slug}", actor_user_id=admin.id)
    return dict(tool)


@router_admin_sync.post(
    "/tools/import", response_model=ImportToolsResponse, dependencies=[Depends(verify_csrf)]
)
async def import_tools(
    body: ImportToolsBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Add or update tools from CSV text and sync their repositories."""
    result = await import_registry_csv(conn, body.csv)
    await audit_record(
        conn,
        action="tools.imported",
        target="tools:csv",
        actor_user_id=admin.id,
        detail={"tools": result.tools_upserted, "issues": result.issues_count},
    )
    return {
        "tools": result.tools_upserted,
        "syncs_started": result.sources_ensured,
        "issues": result.issues,
    }


def _parse_place(body: CreateSourceBody) -> tuple[str, dict[str, str], str]:
    """Return ``(kind, locator, label)`` of the place *body* points to."""
    if body.drive_folder is not None:
        folder_id = parse_drive_folder(body.drive_folder)
        if folder_id is None:
            raise HTTPException(status_code=422, detail="Paste the address of a Drive folder")
        return "drive_file", {"folder_id": folder_id}, "This Drive folder"
    repo = parse_github_repo(body.repo or "")
    if repo is None:
        raise HTTPException(status_code=422, detail="Write the repository as owner/repo")
    return "github_repo", {"repo": repo, "branch": body.branch}, f"{repo} ({body.branch})"


@router_admin_sync.post(
    "/sources", response_model=SourceStatus, status_code=201, dependencies=[Depends(verify_csrf)]
)
async def create_source(
    body: CreateSourceBody,
    admin: UserRow = Depends(require_admin),
    conn: AsyncConnection = Depends(get_db_conn, scope="function"),
) -> dict[str, Any]:
    """Link a GitHub repository or a Google Drive folder to an existing tool."""
    kind, locator, label = _parse_place(body)
    # The row lock stops a double click from adding the same source twice.
    found = await conn.execute(
        sa.select(t_tools.c.id, t_tools.c.space_id, t_tools.c.name)
        .where(t_tools.c.id == body.tool_id)
        .with_for_update()
    )
    tool = found.mappings().fetchone()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not found")
    existing = await conn.execute(
        sa.select(t_sources.c.id).where(
            t_sources.c.tool_id == body.tool_id,
            t_sources.c.kind == kind,
            t_sources.c.locator.contains(locator),
        )
    )
    if existing.first() is not None:
        raise HTTPException(status_code=409, detail=f"{label} is already added")

    source_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_sources).values(
            id=source_id,
            space_id=tool["space_id"],
            tool_id=body.tool_id,
            kind=kind,
            locator=locator,
            status="active",
        )
    )
    await audit_record(
        conn,
        action="source.created",
        target=f"source:{source_id}",
        actor_user_id=admin.id,
        detail=locator,
    )
    return {
        "id": source_id,
        "tool_id": body.tool_id,
        "tool_name": tool["name"],
        "kind": kind,
        "locator": locator,
        "status": "active",
        "status_detail": None,
        "last_revision": None,
        "last_synced_at": None,
    }
