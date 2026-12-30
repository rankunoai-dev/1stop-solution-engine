"""Match score: how much of a problem one tool solves (R2.1, D-30).

The fused search score (RRF) only says which text came first.  The best text of a
useless result list gets the same score as a perfect one, so it cannot tell a full
match from no match.  This module measures the match itself:

1. The problem is split into requirements, one per sentence or joined action.
2. The normal hybrid search picks the few tools worth looking at.
3. Every requirement gets a score per tool: the share of its key words that one
   section of the tool's documents has, or the closeness in meaning, whichever is
   higher.  Sections on limitations are left out: "it cannot sort" is no match.
4. The score of a tool is the average.  A key word that the tool's documents never
   mention keeps the tool out of the full matches, because one word can change
   everything ("in German").

No AI call is made here.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from enum import StrEnum
from typing import Any, Protocol, Self

import sqlalchemy as sa
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from src.core.schemas import StrictModel
from src.modules.platform.tables import t_settings_kv
from src.modules.retrieval.hybrid import RetrievalParams, hybrid_search
from src.modules.retrieval.ranking import merge_matches

__all__ = [
    "MATCH_THRESHOLDS_KEY",
    "MatchState",
    "MatchThresholds",
    "QueryEmbedder",
    "RequirementScore",
    "ToolMatch",
    "find_best_tool",
    "load_thresholds",
    "score_to_state",
    "split_requirements",
]

MATCH_THRESHOLDS_KEY = "match_thresholds"
"""``settings_kv`` key that replaces the default borders."""

MAX_REQUIREMENTS = 8
_MAX_CANDIDATES = 5

# Cosine similarity that counts as "not related" and as "the same thing".
# Provisional: check with real questions and the real embedding model (S-05).
_UNRELATED = 0.55
_SAME = 0.80


class QueryEmbedder(Protocol):
    """The part of an embedding model that this module needs."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per text."""
        ...


class MatchState(StrEnum):
    """What the score means for the user."""

    FULL = "full_match"
    PARTIAL = "partial_match"
    NONE = "no_match"


class MatchThresholds(StrictModel):
    """Borders between the three states."""

    full: float = Field(default=0.80, ge=0, le=1)
    partial: float = Field(default=0.40, ge=0, le=1)

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.partial > self.full:
            raise ValueError("partial must not be above full")
        return self


class RequirementScore(StrictModel):
    """How well one tool covers one requirement, from 0 to 1."""

    text: str
    score: float


class ToolMatch(StrictModel):
    """How well one tool covers the whole problem."""

    tool_id: uuid.UUID
    requirements: list[RequirementScore]
    missing_words: list[str] = Field(default_factory=list)

    @property
    def average(self) -> float:
        """Return the average over the requirements."""
        return sum(r.score for r in self.requirements) / len(self.requirements)

    def score(self, thresholds: MatchThresholds) -> float:
        """Return the score; an unknown key word keeps it at the full-match border."""
        return min(self.average, thresholds.full) if self.missing_words else self.average


def score_to_state(score: float, thresholds: MatchThresholds) -> MatchState:
    """Return the state for *score*; both borders belong to the partial match."""
    if score > thresholds.full:
        return MatchState.FULL
    return MatchState.PARTIAL if score >= thresholds.partial else MatchState.NONE


async def load_thresholds(conn: AsyncConnection) -> MatchThresholds:
    """Return the borders an admin saved, or the defaults."""
    result = await conn.execute(
        sa.select(t_settings_kv.c.value).where(t_settings_kv.c.key == MATCH_THRESHOLDS_KEY)
    )
    saved: Any = result.scalar_one_or_none()
    return MatchThresholds.model_validate(saved) if saved else MatchThresholds()


# ---------------------------------------------------------------------------
# Requirements
# ---------------------------------------------------------------------------

_SPLIT_RE = re.compile(
    r"[.!?;]+(?:\s+|$)|\n+|,?\s+and\s+then\s+|,\s+(?:and|then)\s+", re.IGNORECASE
)
_WORD_RE = re.compile(r"[^\W_]+")

# Words that say nothing about the job.  Postgres drops "the", "and" and the like.
_FILLER_TEXT = """
hello hi hey thanks thank please help need needs want wants would like can could you we
our us my me your i tool tools use using way able also just some something every each all
any new get make let there is it them this that these those same one ones
"""
_FILLER = frozenset(_FILLER_TEXT.split())


def _key_words(text: str) -> list[str]:
    words = (w.lower() for w in _WORD_RE.findall(text))
    return [w for w in dict.fromkeys(words) if len(w) > 1 and w not in _FILLER]


def split_requirements(problem: str) -> list[str]:
    """Split *problem* into the separate things the user asks for.

    Everything after the last allowed requirement stays part of that one, so a long
    problem is never judged on its first half only.
    """
    parts = [p.strip(" ,-*\t") for p in _SPLIT_RE.split(problem)]
    parts = [p for p in parts if _key_words(p)]
    if len(parts) > MAX_REQUIREMENTS:
        parts[MAX_REQUIREMENTS - 1 :] = [". ".join(parts[MAX_REQUIREMENTS - 1 :])]
    return parts


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

_NOT_A_CAPABILITY = (
    "limitation|guardrail|not supported|unsupported|out of scope|cannot|does not|known gaps|roadmap"
)

_STEMS_SQL = """\
SELECT word, tsvector_to_array(to_tsvector('english', word)) AS stems
FROM unnest(CAST(:words AS text[])) AS word
"""

# A stored section starts with a line that names tool, document and type, and with the
# last words of the section before it.  Both are cut off here: they are not what this
# section says, and the section before it can be the one on limitations.
_SECTIONS_CTE = """\
WITH sections AS MATERIALIZED (
  SELECT c.tool_id, c.embedding,
    to_tsvector('english', substr(
      regexp_replace(c.text, '^Tool: [^\\n]*', ''),
      greatest(1, strpos(
        regexp_replace(c.text, '^Tool: [^\\n]*', ''),
        '# ' || c.heading_path[cardinality(c.heading_path)]
      ))
    )) AS words
  FROM onestop.chunks c
  JOIN onestop.document_versions dv ON dv.id = c.document_version_id
  JOIN onestop.documents d ON d.id = dv.document_id
  WHERE c.space_id = CAST(:space_id AS uuid)
    AND c.tool_id = ANY(CAST(:tool_ids AS uuid[]))
    AND c.is_active
    AND NOT d.is_deleted
    AND (NOT c.restricted OR :can_see_restricted)
    AND NOT EXISTS (
      SELECT 1 FROM unnest(c.heading_path) AS heading WHERE heading ~* :not_a_capability
    )
)
"""

_SCORES_SQL = (
    _SECTIONS_CTE  # noqa: S608 - only fixed text, values are bound
    + """\
SELECT s.tool_id, r.n,
  max(1 - (s.embedding <=> CAST(r.vector AS vector))) AS closeness,
  max((
    SELECT count(*) FROM jsonb_array_elements_text(r.stems) AS stem
    WHERE stem = ANY(tsvector_to_array(s.words))
  )) AS found
FROM sections s
CROSS JOIN jsonb_to_recordset(CAST(:requirements AS jsonb))
  AS r(n int, vector text, stems jsonb)
GROUP BY s.tool_id, r.n
"""
)

_KNOWN_SQL = (
    _SECTIONS_CTE
    + """\
SELECT DISTINCT s.tool_id, stem
FROM sections s
JOIN unnest(CAST(:stems AS text[])) AS stem ON stem = ANY(tsvector_to_array(s.words))
"""
)


async def find_best_tool(
    conn: AsyncConnection,
    embedder: QueryEmbedder,
    space_id: uuid.UUID,
    problem: str,
    *,
    tool_id: uuid.UUID | None = None,
    can_see_restricted: bool = False,
) -> ToolMatch | None:
    """Return the tool that covers most of *problem*, or ``None`` when nothing was found.

    Args:
        conn: Open database connection.
        embedder: Model that made the vectors of the stored sections.
        space_id: Knowledge space to look in.
        problem: The user's own words.
        tool_id: Score only this tool.
        can_see_restricted: True for admins.
    """
    texts = split_requirements(problem)
    if not texts:
        return None
    vectors = await asyncio.to_thread(embedder.embed, texts)
    if tool_id is not None:
        candidates = [tool_id]
    else:
        candidates = await _candidates(conn, space_id, texts, vectors, can_see_restricted)
    if not candidates:
        return None

    words = {text: _key_words(text) for text in texts}
    stem_rows = await conn.execute(
        sa.text(_STEMS_SQL), {"words": sorted({w for found in words.values() for w in found})}
    )
    stems = {str(row.word): [str(s) for s in row.stems] for row in stem_rows if row.stems}
    per_text = {
        text: sorted({s for w in found for s in stems.get(w, [])}) for text, found in words.items()
    }

    where = {
        "space_id": str(space_id),
        "tool_ids": [str(c) for c in candidates],
        "can_see_restricted": can_see_restricted,
        "not_a_capability": _NOT_A_CAPABILITY,
    }
    requirements = [
        {"n": n, "vector": json.dumps(vector), "stems": per_text[text]}
        for n, (text, vector) in enumerate(zip(texts, vectors, strict=True))
    ]
    scores: dict[uuid.UUID, dict[int, float]] = {}
    for row in await conn.execute(
        sa.text(_SCORES_SQL), {**where, "requirements": json.dumps(requirements)}
    ):
        shared = int(row.found) / max(1, len(per_text[texts[row.n]]))
        meaning = (float(row.closeness or 0.0) - _UNRELATED) / (_SAME - _UNRELATED)
        scores.setdefault(row.tool_id, {})[row.n] = min(1.0, max(shared, meaning, 0.0))

    known: dict[uuid.UUID, set[str]] = {}
    all_stems = sorted({s for found in per_text.values() for s in found})
    for row in await conn.execute(sa.text(_KNOWN_SQL), {**where, "stems": all_stems}):
        known.setdefault(row.tool_id, set()).add(str(row.stem))

    matches = [
        ToolMatch(
            tool_id=tool,
            requirements=[
                RequirementScore(text=text, score=round(by_text.get(n, 0.0), 3))
                for n, text in enumerate(texts)
            ],
            missing_words=[
                word for word, parts in stems.items() if not set(parts) & known.get(tool, set())
            ],
        )
        for tool, by_text in scores.items()
    ]
    return max(matches, key=lambda m: (m.average, -len(m.missing_words)), default=None)


async def _candidates(
    conn: AsyncConnection,
    space_id: uuid.UUID,
    texts: list[str],
    vectors: list[list[float]],
    can_see_restricted: bool,
) -> list[uuid.UUID]:
    """Return the tools that the normal search finds, the best ones first."""
    found = [
        await hybrid_search(
            conn,
            RetrievalParams(
                space_id=space_id,
                query=text,
                query_vector=vector,
                can_see_restricted=can_see_restricted,
            ),
        )
        for text, vector in zip(texts, vectors, strict=True)
    ]
    ranked = sorted(merge_matches(*found), key=lambda m: m.rrf_score, reverse=True)
    return list(dict.fromkeys(m.tool_id for m in ranked))[:_MAX_CANDIDATES]
