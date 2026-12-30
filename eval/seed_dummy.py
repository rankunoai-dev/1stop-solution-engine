"""Load the dummy tools of ``eval/dummy_tools`` into a database.

The documents go through the real chunker and the cards through the real approval,
so the prompt card pipeline sees the same data as for a tool from GitHub.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from src.integrations.embeddings.base import Embedder
from src.modules.catalog.review import approve_card, create_card, submit_for_review, update_card
from src.modules.catalog.schemas import CardFieldEvidence, ToolCard
from src.modules.ingestion.onestop_yaml import OneStopYaml
from src.modules.ingestion.pipeline import classify_file_meta, index_document
from src.modules.platform.tables import (
    t_document_versions,
    t_documents,
    t_sources,
    t_spaces,
    t_tools,
    t_users,
)

DUMMY_TOOLS_DIR = Path(__file__).parent / "dummy_tools"


async def seed_dummy_tools(
    conn: AsyncConnection, embedder: Embedder, *, space_id: uuid.UUID | None = None
) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    """Add the dummy tools to a space (a new one by default); return it and the tool ids.

    A tool that is already there is left alone.
    """
    if space_id is None:
        space_id = uuid.uuid4()
        await conn.execute(
            sa.insert(t_spaces).values(id=space_id, slug=f"dummy-{space_id.hex[:8]}", name="Dummy")
        )
    approver = uuid.uuid4()
    await conn.execute(
        sa.insert(t_users).values(
            id=approver, email=f"dummy-{approver.hex[:8]}@example.test", is_active=False
        )
    )
    tools = {}
    for folder in sorted(p for p in DUMMY_TOOLS_DIR.iterdir() if p.is_dir()):
        if not (folder / "tool_card.json").exists():
            continue
        tools[folder.name] = await _seed_tool(conn, embedder, space_id, approver, folder)
    return space_id, tools


async def _seed_tool(
    conn: AsyncConnection,
    embedder: Embedder,
    space_id: uuid.UUID,
    approver: uuid.UUID,
    folder: Path,
) -> uuid.UUID:
    existing = await conn.execute(
        sa.select(t_tools.c.id).where(
            t_tools.c.space_id == space_id, t_tools.c.slug == folder.name
        )
    )
    if (found := existing.scalar_one_or_none()) is not None:
        return found

    about = json.loads((folder / "tool_card.json").read_text(encoding="utf-8"))
    card = ToolCard.model_validate(about["card"])
    tool_id, source_id = uuid.uuid4(), uuid.uuid4()
    await conn.execute(
        sa.insert(t_tools).values(
            id=tool_id,
            space_id=space_id,
            slug=folder.name,
            name=about["name"],
            summary=about["summary"],
            maintainer_email=about["maintainer_email"],
        )
    )
    await conn.execute(
        sa.insert(t_sources).values(
            id=source_id,
            space_id=space_id,
            tool_id=tool_id,
            kind="manual",
            locator={"folder": f"eval/dummy_tools/{folder.name}"},
        )
    )
    for file in sorted(folder.glob("*.md")):
        content = file.read_text(encoding="utf-8")
        meta = classify_file_meta(file.name, content, OneStopYaml())
        document_id, version_id = uuid.uuid4(), uuid.uuid4()
        await conn.execute(
            sa.insert(t_documents).values(
                id=document_id,
                space_id=space_id,
                tool_id=tool_id,
                source_id=source_id,
                path=file.name,
                title=meta.title,
                doc_type=str(meta.doc_type),
            )
        )
        await conn.execute(
            sa.insert(t_document_versions).values(
                id=version_id,
                document_id=document_id,
                revision="dummy",
                content_hash=hashlib.sha256(content.encode()).hexdigest(),
                raw_content=content,
                byte_size=len(content.encode()),
            )
        )
        await conn.execute(
            sa.update(t_documents)
            .where(t_documents.c.id == document_id)
            .values(current_version_id=version_id)
        )

    await create_card(conn, tool_id)
    await update_card(conn, tool_id, card, CardFieldEvidence())
    await submit_for_review(conn, tool_id)
    await approve_card(conn, tool_id, approver, space_id, source_id, folder.name, card)
    documents = await conn.execute(sa.select(t_documents.c.id).where(t_documents.c.tool_id == tool_id))
    for document_id in documents.scalars().all():
        await index_document(conn, document_id, embedder)
    return tool_id
