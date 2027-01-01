"""Tool registry sync (R1.2).

Reads the list of tools from an uploaded CSV or from the Excel file or Google
Sheet on Google Drive, updates the ``tools`` and ``sources`` tables and records
a ``registry_snapshots`` row.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.errors import ConfigurationError, IntegrationError
from src.integrations.gdrive.client import GoogleDriveClient
from src.integrations.gdrive.registry import RegistryRow, parse_registry_csv, xlsx_to_csv
from src.modules.ingestion.sync import enqueue_sync_source
from src.modules.platform import jobs
from src.modules.platform.settings import OneStopSettings, get_onestop_settings
from src.modules.platform.tables import (
    t_audit_log,
    t_registry_snapshots,
    t_sources,
    t_spaces,
    t_tools,
)

__all__ = [
    "REGISTRY_SYNC_KIND",
    "RegistrySyncResult",
    "drive_is_configured",
    "enqueue_registry_sync",
    "import_registry_csv",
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
    issues: list[str] = field(default_factory=list)
    # Repo sources that are new or point somewhere else, so they need a sync.
    changed_sources: list[uuid.UUID] = field(default_factory=list)

    @property
    def sources_ensured(self) -> int:
        """Number of repo sources that were added or changed."""
        return len(self.changed_sources)

    @property
    def issues_count(self) -> int:
        """Number of rows or cells that could not be used."""
        return len(self.issues)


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
    if row.row_key != row.slug:
        # The sheet has its own ids, so a renamed tool is still the same tool.
        known = await conn.execute(
            sa.update(t_tools)
            .where(t_tools.c.space_id == space_id, t_tools.c.registry_row_key == row.row_key)
            .values(**given, updated_at=sa.text("now()"))
            .returning(t_tools.c.id)
        )
        known_id = known.scalars().first()
        if known_id is not None:
            return cast(uuid.UUID, known_id)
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
) -> uuid.UUID | None:
    """Create or update the tool's repo source; return its id if anything changed.

    A tool can have more repositories than the one in the list.  Those that an
    admin added are never changed here; the audit log tells which ones they are.
    """
    by_admin = sa.exists().where(
        t_audit_log.c.action == "source.created",
        t_audit_log.c.target == sa.func.concat("source:", sa.cast(t_sources.c.id, sa.Text)),
    )
    existing = await conn.execute(
        sa.select(t_sources.c.id, t_sources.c.locator, by_admin.label("by_admin"))
        .where(
            t_sources.c.tool_id == tool_id,
            t_sources.c.kind == "github_repo",
        )
        .order_by(t_sources.c.created_at, t_sources.c.id)
    )
    sources = existing.mappings().all()
    same_repo = [s for s in sources if (s["locator"] or {}).get("repo", "").lower() == repo.lower()]
    if any(s["by_admin"] for s in same_repo):
        return None  # the admin linked this repository already, with a branch of their choice
    source = next(iter(same_repo or [s for s in sources if not s["by_admin"]]), None)
    if source is not None:
        old = dict(source["locator"] or {})
        new = {**old, "repo": repo, "branch": branch or old.get("branch") or "main"}
        if new == old:
            return None
        # Forget the old revision so the next sync reads the new repo or branch.
        await conn.execute(
            sa.update(t_sources)
            .where(t_sources.c.id == source["id"])
            .values(locator=new, last_revision=None, updated_at=sa.text("now()"))
        )
        return cast(uuid.UUID, source["id"])
    new_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_sources).values(
            id=new_id,
            space_id=space_id,
            tool_id=tool_id,
            kind="github_repo",
            locator={"repo": repo, "branch": branch or "main"},
            status="active",
        )
    )
    return new_id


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
    changed_sources: list[uuid.UUID] = []
    for row in rows:
        tool_id = await _upsert_tool(conn, space_id, row)
        if row.repo:
            changed = await _ensure_github_source(conn, space_id, tool_id, row.repo, row.branch)
            if changed is not None:
                changed_sources.append(changed)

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
        issues=issue_list,
        changed_sources=changed_sources,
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


async def _ensure_registry_source(
    conn: AsyncConnection, locator: dict[str, Any] | None = None
) -> tuple[uuid.UUID, uuid.UUID, str | None]:
    """Return ``(source_id, space_id, last_revision)`` of the registry source.

    It is created on first use, so an admin never has to add it by hand.
    """
    # Two imports at the same time must not create it twice.
    await conn.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext('registry-source'))"))
    found = await conn.execute(
        sa.select(t_sources.c.id, t_sources.c.space_id, t_sources.c.last_revision)
        .where(t_sources.c.kind == "drive_registry")
        .order_by(t_sources.c.created_at)
        .limit(1)
    )
    row = found.mappings().fetchone()
    if row is not None:
        if locator is not None:
            await conn.execute(
                sa.update(t_sources).where(t_sources.c.id == row["id"]).values(locator=locator)
            )
        return row["id"], row["space_id"], row["last_revision"]

    space = await conn.execute(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
    space_id = cast(uuid.UUID, space.scalar_one())
    source_id = uuid.uuid4()
    await conn.execute(
        sa.insert(t_sources).values(
            id=source_id,
            space_id=space_id,
            tool_id=None,
            kind="drive_registry",
            locator=locator or {},
            status="active",
        )
    )
    return source_id, space_id, None


async def import_registry_csv(
    conn: AsyncConnection,
    csv_text: str,
    *,
    revision: str | None = None,
    locator: dict[str, Any] | None = None,
) -> RegistrySyncResult:
    """Import *csv_text* and start a sync for every new or changed repository."""
    source_id, space_id, _ = await _ensure_registry_source(conn, locator)
    result = await sync_registry_csv(conn, space_id, source_id, csv_text)
    await conn.execute(
        sa.update(t_sources)
        .where(t_sources.c.id == source_id)
        .values(last_revision=revision, last_synced_at=sa.text("now()"))
    )
    for changed in result.changed_sources:
        await enqueue_sync_source(conn, changed)
    return result


def drive_is_configured(settings: OneStopSettings) -> bool:
    """Return True when all three Google Drive settings are filled in."""
    return bool(
        settings.gdrive_service_account_json_b64
        and settings.gdrive_registry_folder_id
        and settings.gdrive_registry_file_name
    )


async def enqueue_registry_sync(conn: AsyncConnection) -> uuid.UUID | None:
    """Queue a sync of the Drive registry; ``None`` when Drive is not set up.

    A sync that is still waiting is reused.
    """
    if not drive_is_configured(get_onestop_settings()):
        return None
    await conn.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext('registry-sync'))"))
    waiting = await conn.execute(
        sa.text(
            """
            SELECT id FROM onestop.jobs
            WHERE kind = :kind AND status IN ('queued', 'failed', 'running')
              AND NOT payload ? 'csv'
            ORDER BY created_at LIMIT 1
            """
        ),
        {"kind": REGISTRY_SYNC_KIND},
    )
    waiting_id: Any = waiting.scalar_one_or_none()
    if waiting_id is not None:
        return uuid.UUID(str(waiting_id))
    return await jobs.enqueue(conn, REGISTRY_SYNC_KIND, {})


def _download_registry(settings: OneStopSettings, last_revision: str | None) -> tuple[str, str]:
    """Return ``(revision, csv_text)``; the text is empty when nothing changed."""
    key = settings.gdrive_service_account_json_b64
    folder_id = settings.gdrive_registry_folder_id
    file_name = settings.gdrive_registry_file_name
    if key is None or not folder_id or not file_name:
        raise ConfigurationError(
            "Set GDRIVE_SERVICE_ACCOUNT_JSON_B64, GDRIVE_REGISTRY_FOLDER_ID and "
            "GDRIVE_REGISTRY_FILE_NAME to read the registry from Google Drive"
        )
    with GoogleDriveClient(key.get_secret_value()) as client:
        file = client.find_file(folder_id, file_name)
        if file is None:
            raise IntegrationError("gdrive", f"'{file_name}' was not found in the shared folder")
        revision = f"{file.id}:{file.modified_time}"
        if file.modified_time and revision == last_revision:
            return revision, ""
        data = client.download(file)
    if file.mime_type.startswith("text/"):
        return revision, data.decode("utf-8-sig", errors="replace")
    return revision, xlsx_to_csv(data)


async def _handle_registry_sync(job: jobs.ClaimedJob) -> None:
    """Job handler for ``registry.sync``: a ``csv`` payload, else Google Drive."""
    from src.modules.platform.db import transaction  # noqa: PLC0415

    csv_text = job.payload.get("csv")
    revision: str | None = None
    locator: dict[str, Any] | None = None
    if not isinstance(csv_text, str) or not csv_text.strip():
        settings = get_onestop_settings()
        locator = {
            "folder_id": settings.gdrive_registry_folder_id,
            "file_name": settings.gdrive_registry_file_name,
        }
        async with transaction() as conn:
            _, _, last_revision = await _ensure_registry_source(conn)
        # No transaction is open while waiting for Google.
        revision, csv_text = await asyncio.to_thread(_download_registry, settings, last_revision)
        if not csv_text:
            _logger.info("registry.sync job=%s: the Drive file has not changed", job.id)
            return

    async with transaction() as conn:
        result = await import_registry_csv(conn, csv_text, revision=revision, locator=locator)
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
