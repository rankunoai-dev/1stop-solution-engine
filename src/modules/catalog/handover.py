"""Handover questionnaire operations (R1.11).

The handover form captures the tool author's tacit knowledge as
``t_handover_answers`` rows (D-29).  Once all 8 questions are answered,
``create_faq_documents`` writes one ``faq`` document row per answer so the
next embedding pass can index them for retrieval.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.catalog.schemas import HANDOVER_QUESTIONS
from src.modules.ingestion.sync import enqueue_index_document
from src.modules.platform.tables import (
    t_document_versions,
    t_documents,
    t_handover_answers,
)

__all__ = [
    "create_faq_documents",
    "get_handover_state",
    "is_handover_complete",
    "save_answer",
]


async def get_handover_state(conn: AsyncConnection, tool_id: uuid.UUID) -> dict[str, str]:
    """Return ``{question_key: answer}`` for every answered question."""
    result = await conn.execute(
        sa.select(t_handover_answers.c.question_key, t_handover_answers.c.answer)
        .where(t_handover_answers.c.tool_id == tool_id)
        .order_by(t_handover_answers.c.answered_at.asc())
    )
    return {row["question_key"]: row["answer"] for row in result.mappings()}


async def save_answer(
    conn: AsyncConnection,
    tool_id: uuid.UUID,
    question_key: str,
    answer: str,
    answered_by: uuid.UUID | None = None,
) -> None:
    """Insert or replace the answer for *question_key*.

    Raises:
        ValueError: If *question_key* is not in ``HANDOVER_QUESTIONS``.
    """
    if question_key not in HANDOVER_QUESTIONS:
        raise ValueError(f"Unknown question key: {question_key!r}")

    # No unique constraint on (tool_id, question_key) — use delete + insert.
    await conn.execute(
        sa.delete(t_handover_answers).where(
            t_handover_answers.c.tool_id == tool_id,
            t_handover_answers.c.question_key == question_key,
        )
    )
    await conn.execute(
        sa.insert(t_handover_answers).values(
            tool_id=tool_id,
            question_key=question_key,
            answer=answer,
            answered_by=answered_by,
        )
    )


def is_handover_complete(answers: dict[str, str]) -> bool:
    """Return ``True`` when all 8 questions have been answered."""
    return set(HANDOVER_QUESTIONS.keys()) <= set(answers.keys())


async def create_faq_documents(
    conn: AsyncConnection,
    tool_id: uuid.UUID,
    space_id: uuid.UUID,
    source_id: uuid.UUID,
    tool_slug: str,
    answers: dict[str, str],
) -> int:
    """Upsert one FAQ document row per answered question; return count written."""
    count = 0
    for key, answer in answers.items():
        question = HANDOVER_QUESTIONS.get(key, key)
        content = f"# FAQ: {question}\n\n{answer}\n"
        path = f"handover/{tool_slug}/{key}.md"
        content_hash = hashlib.sha256(content.encode()).hexdigest()

        ins = pg_insert(t_documents).values(
            source_id=source_id,
            space_id=space_id,
            tool_id=tool_id,
            path=path,
            title=f"FAQ: {question}",
            doc_type="faq",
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
                revision=f"handover-{int(time.time())}",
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
        count += 1
    return count
