"""Tool-card review workflow: state machine, signed links, document indexing (R1.11).

State machine: ``draft`` → ``in_review`` → ``published``; ``reopen_card`` goes back
from either of the last two to ``draft``.

- ``draft``: card fields can be edited; the LLM drafter writes here.
- ``in_review``: locked for editing; a signed review link is sent to the author.
- ``published``: a ``card`` document is upserted in ``t_documents`` so the
  next scheduled embedding pass can index it for retrieval.

The signed review link uses HMAC-SHA256 so the URL carries its own expiry
and cannot be forged without the session secret.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.catalog.schemas import CardFieldEvidence, CardState, ToolCard
from src.modules.ingestion.sync import enqueue_index_document
from src.modules.platform.tables import (
    t_document_versions,
    t_documents,
    t_tool_cards,
)

__all__ = [
    "CardRow",
    "approve_card",
    "create_card",
    "get_card",
    "make_review_link",
    "reopen_card",
    "submit_for_review",
    "update_card",
    "verify_review_link",
]

_REVIEW_EXPIRY_S = 14 * 24 * 3600  # 14 days


@dataclass
class CardRow:
    """In-memory representation of a ``t_tool_cards`` row."""

    tool_id: uuid.UUID
    state: CardState
    card: ToolCard
    evidence: CardFieldEvidence
    drafted_model: str | None
    version: int


async def get_card(conn: AsyncConnection, tool_id: uuid.UUID) -> CardRow | None:
    """Return the card for *tool_id*, or ``None`` if none exists."""
    result = await conn.execute(sa.select(t_tool_cards).where(t_tool_cards.c.tool_id == tool_id))
    row = result.mappings().fetchone()
    if row is None:
        return None
    return CardRow(
        tool_id=row["tool_id"],
        state=CardState(row["state"]),
        card=ToolCard.model_validate(row["card"]),
        evidence=CardFieldEvidence.model_validate(row["evidence"]),
        drafted_model=row["drafted_model"],
        version=row["version"],
    )


async def create_card(conn: AsyncConnection, tool_id: uuid.UUID) -> None:
    """Insert a fresh draft card for *tool_id* (no-op if one already exists)."""
    ins = pg_insert(t_tool_cards).values(
        tool_id=tool_id,
        state="draft",
        card={},
        evidence={},
    )
    await conn.execute(ins.on_conflict_do_nothing(index_elements=["tool_id"]))


async def update_card(
    conn: AsyncConnection,
    tool_id: uuid.UUID,
    card: ToolCard,
    evidence: CardFieldEvidence,
    drafted_model: str | None = None,
) -> None:
    """Update card fields; only takes effect when the card is in ``draft`` state."""
    values: dict[str, Any] = {
        "card": card.model_dump(),
        "evidence": evidence.model_dump(),
        "updated_at": sa.text("now()"),
        "version": t_tool_cards.c.version + 1,
    }
    if drafted_model is not None:
        values["drafted_model"] = drafted_model
        values["drafted_at"] = sa.text("now()")
    await conn.execute(
        sa.update(t_tool_cards)
        .where(
            t_tool_cards.c.tool_id == tool_id,
            t_tool_cards.c.state == CardState.DRAFT,
        )
        .values(**values)
    )


async def submit_for_review(conn: AsyncConnection, tool_id: uuid.UUID) -> None:
    """Transition a ``draft`` card to ``in_review``."""
    await conn.execute(
        sa.update(t_tool_cards)
        .where(
            t_tool_cards.c.tool_id == tool_id,
            t_tool_cards.c.state == CardState.DRAFT,
        )
        .values(state=CardState.IN_REVIEW, updated_at=sa.text("now()"))
    )


async def reopen_card(conn: AsyncConnection, tool_id: uuid.UUID) -> bool:
    """Move a card in review or published back to ``draft`` so it can be edited.

    The last published document stays searchable until the next approval
    replaces it.

    Returns:
        ``False`` when there is no card in one of those two states.
    """
    result = await conn.execute(
        sa.update(t_tool_cards)
        .where(
            t_tool_cards.c.tool_id == tool_id,
            t_tool_cards.c.state.in_([CardState.IN_REVIEW, CardState.PUBLISHED]),
        )
        .values(state=CardState.DRAFT, updated_at=sa.text("now()"))
    )
    return result.rowcount > 0


async def approve_card(
    conn: AsyncConnection,
    tool_id: uuid.UUID,
    approved_by: uuid.UUID,
    space_id: uuid.UUID,
    source_id: uuid.UUID,
    tool_slug: str,
    card: ToolCard,
) -> None:
    """Transition an ``in_review`` card to ``published`` and upsert its document."""
    await conn.execute(
        sa.update(t_tool_cards)
        .where(
            t_tool_cards.c.tool_id == tool_id,
            t_tool_cards.c.state == CardState.IN_REVIEW,
        )
        .values(
            state=CardState.PUBLISHED,
            approved_by=approved_by,
            approved_at=sa.text("now()"),
            updated_at=sa.text("now()"),
        )
    )
    await _upsert_card_document(conn, source_id, space_id, tool_id, tool_slug, card)


async def _upsert_card_document(
    conn: AsyncConnection,
    source_id: uuid.UUID,
    space_id: uuid.UUID,
    tool_id: uuid.UUID,
    tool_slug: str,
    card: ToolCard,
) -> None:
    """Write (or update) the card document row so the indexer can embed it later."""
    content = _card_to_markdown(card)
    path = f"card/{tool_slug}.md"
    content_hash = hashlib.sha256(content.encode()).hexdigest()

    ins = pg_insert(t_documents).values(
        source_id=source_id,
        space_id=space_id,
        tool_id=tool_id,
        path=path,
        title=f"Tool card: {tool_slug}",
        doc_type="card",
        authoritative=True,
        restricted=False,
    )
    stmt = ins.on_conflict_do_update(
        index_elements=["source_id", "path"],
        set_={
            "title": ins.excluded.title,
            "is_deleted": False,
            "updated_at": sa.text("now()"),
        },
    ).returning(t_documents.c.id)
    result = await conn.execute(stmt)
    doc_id = cast(uuid.UUID, result.scalar_one())

    ver_stmt = (
        sa.insert(t_document_versions)
        .values(
            document_id=doc_id,
            revision=f"card-{int(time.time())}",
            content_hash=content_hash,
            raw_content=content,
            byte_size=len(content.encode()),
        )
        .returning(t_document_versions.c.id)
    )
    ver_result = await conn.execute(ver_stmt)
    version_id = cast(uuid.UUID, ver_result.scalar_one())

    await conn.execute(
        sa.update(t_documents)
        .where(t_documents.c.id == doc_id)
        .values(current_version_id=version_id, updated_at=sa.text("now()"))
    )
    await enqueue_index_document(conn, doc_id, version_id)


def _card_to_markdown(card: ToolCard) -> str:
    """Render *card* as a Markdown string for document indexing."""
    sections: list[str] = []
    if card.problem:
        sections.append(f"## Problem\n{card.problem}")
    if card.inputs:
        sections.append(f"## Inputs\n{card.inputs}")
    if card.outputs:
        sections.append(f"## Outputs\n{card.outputs}")
    if card.link:
        sections.append(f"## Link\n{card.link}")
    if card.how_to_run:
        sections.append(f"## How to Run\n{card.how_to_run}")
    if card.stack:
        sections.append(f"## Stack\n{card.stack}")
    if card.entry_points:
        items = "\n".join(f"- {e}" for e in card.entry_points)
        sections.append(f"## Entry Points\n{items}")
    if card.capabilities:
        items = "\n".join(f"- {c}" for c in card.capabilities)
        sections.append(f"## Capabilities\n{items}")
    if card.guardrails:
        items = "\n".join(f"- {g}" for g in card.guardrails)
        sections.append(f"## Guardrails\n{items}")
    if card.limitations:
        items = "\n".join(f"- {lim}" for lim in card.limitations)
        sections.append(f"## Limitations\n{items}")
    return "\n\n".join(sections)


def make_review_link(tool_id: uuid.UUID, base_url: str, secret: str) -> str:
    """Return a signed review URL valid for 14 days."""
    expiry = int(time.time()) + _REVIEW_EXPIRY_S
    msg = f"{tool_id}:{expiry}".encode()
    sig = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return f"{base_url}/review/{tool_id}?expiry={expiry}&sig={sig}"


def verify_review_link(
    tool_id: uuid.UUID,
    expiry: int,
    sig: str,
    secret: str,
) -> bool:
    """Return ``True`` iff the signature is valid and the link has not expired."""
    if int(time.time()) > expiry:
        return False
    msg = f"{tool_id}:{expiry}".encode()
    expected = hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
