"""Tool registry sync handler (R1.2).

Upserts tools and GitHub sources parsed from a registry CSV snapshot into
Postgres and records a ``registry_snapshots`` audit row.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.gdrive.registry import RegistryRow, parse_registry_csv
from src.modules.platform import jobs
from src.modules.platform.tables import t_registry_snapshots, t_sources, t_tools

__all__ = [
    "REGISTRY_SYNC_KIND",
    "RegistrySyncResult",
    "register_handlers",
    "sync_registry_csv",
    "sync_registry_rows",
]

REGISTRY_SYNC_KIND = "registry.sync"

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegistrySyncResult:
    """Summary counts returned by :func:`sync_registry_rows`."""

    tools_upserted: int
    sources_ensured: int
    issues_count: int


async def _upsert_tool(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    row: RegistryRow,
) -> uuid.UUID:
    given = {
        key: value
        for key, value in {
            "summary": row.summary,
            "status": row.status,
            "is_stable": row.is_stable,
            "author_name": row.author_name,
            "author_email": row.author_email,
            "maintainer_email": row.maintainer_email,
        }.items()
        if value is not None
    }
    # Blank cells are left out: new tools get the column defaults and existing
    # tools keep what they have.
    given |= {"name": row.name, "registry_row_key": row.row_key}
    stmt = (
        pg_insert(t_tools)
        .values(space_id=space_id, slug=row.slug, **given)
        .on_conflict_do_update(
            index_elements=["slug"],
            set_={**given, "updated_at": sa.text("now()")},
        )
        .returning(t_tools.c.id)
    )
    res = await conn.execute(stmt)
    return cast(uuid.UUID, res.scalar_one())


async def _ensure_github_source(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    repo: str,
    branch: str | None,
) -> bool:
    """Create or update the tool's repo source; return whether anything changed."""
    existing = await conn.execute(
        sa.select(t_sources.c.id, t_sources.c.locator)
        .where(
            t_sources.c.tool_id == tool_id,
            t_sources.c.kind == "github_repo",
        )
        .limit(1)
    )
    source = existing.mappings().fetchone()
    if source is not None:
        old = dict(source["locator"] or {})
        new = {**old, "repo": repo, "branch": branch or old.get("branch") or "main"}
        if new == old:
            return False
        # Forget the old revision so the next sync reads the new repo or branch.
        await conn.execute(
            sa.update(t_sources)
            .where(t_sources.c.id == source["id"])
            .values(locator=new, last_revision=None, updated_at=sa.text("now()"))
        )
        return True
    await conn.execute(
        sa.insert(t_sources).values(
            space_id=space_id,
            tool_id=tool_id,
            kind="github_repo",
            locator={"repo": repo, "branch": branch or "main"},
            status="active",
        )
    )
    return True


async def sync_registry_rows(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    source_id: uuid.UUID,
    rows: list[RegistryRow],
    *,
    issues: list[str] | None = None,
) -> RegistrySyncResult:
    """Upsert *rows* into ``tools`` and record a ``registry_snapshots`` row."""
    issue_list = issues or []
    sources_ensured = 0
    for row in rows:
        tool_id = await _upsert_tool(conn, space_id, row)
        if row.repo:
            created = await _ensure_github_source(conn, space_id, tool_id, row.repo, row.branch)
            if created:
                sources_ensured += 1

    await conn.execute(
        sa.insert(t_registry_snapshots).values(
            source_id=source_id,
            row_count=len(rows),
            issues=issue_list,
            snapshot_data={"slugs": [r.slug for r in rows]},
        )
    )
    return RegistrySyncResult(
        tools_upserted=len(rows),
        sources_ensured=sources_ensured,
        issues_count=len(issue_list),
    )


async def sync_registry_csv(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    source_id: uuid.UUID,
    csv_text: str,
) -> RegistrySyncResult:
    """Parse *csv_text* and sync validated rows into Postgres."""
    parsed = parse_registry_csv(csv_text)
    return await sync_registry_rows(conn, space_id, source_id, parsed.rows, issues=parsed.issues)


async def _handle_registry_sync(job: jobs.ClaimedJob) -> None:
    """Job handler for ``registry.sync`` jobs carrying optional ``csv`` payload."""
    csv_text = job.payload.get("csv")
    if not isinstance(csv_text, str) or not csv_text.strip():
        msg = "registry.sync needs a 'csv' payload; the Google Drive download is not built yet"
        raise ValueError(msg)

    from src.modules.platform.db import transaction  # noqa: PLC0415

    async with transaction() as conn:
        source_res = await conn.execute(
            sa.select(t_sources.c.id, t_sources.c.space_id)
            .where(t_sources.c.kind == "drive_registry")
            .limit(1)
        )
        source_row = source_res.mappings().fetchone()
        if source_row is None:
            msg = "no source of kind 'drive_registry' exists"
            raise LookupError(msg)
        result = await sync_registry_csv(
            conn,
            uuid.UUID(str(source_row["space_id"])),
            uuid.UUID(str(source_row["id"])),
            csv_text,
        )
    _logger.info(
        "registry.sync job=%s: tools=%d sources=%d issues=%d",
        job.id,
        result.tools_upserted,
        result.sources_ensured,
        result.issues_count,
    )


def register_handlers() -> None:
    """Register the ``registry.sync`` job handler."""
    jobs.register(REGISTRY_SYNC_KIND, _handle_registry_sync)
