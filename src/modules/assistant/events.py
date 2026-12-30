"""SSE event models for the 1Stop streaming chat API (R1.12, ARCHITECTURE §8.3).

These dataclasses define every event type the ``POST /api/v1/chat`` endpoint
emits.  ``encode_sse`` serialises any of them to the raw SSE wire format so
the chat route only needs one call per event.

Event flow for a successful request::

    StatusEvent(state="searching")
    SourcesEvent(items=[...])
    StatusEvent(state="answering")
    TokenEvent(text=<delta>)          # one or more
    CitationEvent(label=n, ...)       # one per citation marker detected
    DoneEvent(message_id=..., ...)

On abstain::

    StatusEvent(state="searching")
    SourcesEvent(items=[...])
    AbstainEvent(reason="no_relevant_sources")

On cap exceeded::

    StatusEvent(state="searching")
    SourcesEvent(items=[...])
    CapReachedEvent(scope="day")

On error::

    StatusEvent(state="thinking")
    ErrorEvent(code="internal_error")

Chat agent (one StepEvent per action, then an answer, a question or a plan)::

    StatusEvent(state="thinking")
    StepEvent(kind="find_tools", text="Looking for a tool that cleans CSV files")
    PlanEvent(plan={...})             # only for a plan
    TokenEvent(text=<whole answer>)
    DoneEvent(message_id=..., ...)

Cache hit::

    StatusEvent(state="searching")
    TokenEvent(text=<cached answer>)
    DoneEvent(cache_hit=True, ...)
"""

from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any, Literal

__all__ = [
    "AbstainEvent",
    "CapReachedEvent",
    "CitationEvent",
    "DoneEvent",
    "ErrorEvent",
    "PlanEvent",
    "SSEEvent",
    "SourceItem",
    "SourcesEvent",
    "StatusEvent",
    "StepEvent",
    "TokenEvent",
    "encode_sse",
]


@dataclass
class StatusEvent:
    """Signals the current processing state to the client."""

    type: Literal["status"] = dc_field(default="status")
    state: str = "thinking"
    conversation_id: str = ""


@dataclass
class StepEvent:
    """Tells the user what the agent is doing now, in the agent's own words."""

    type: Literal["step"] = dc_field(default="step")
    kind: str = ""
    text: str = ""
    conversation_id: str = ""


@dataclass
class PlanEvent:
    """Carries the finished plan of the agent (``agent_plan.PlanView`` as JSON)."""

    type: Literal["plan"] = dc_field(default="plan")
    plan: dict[str, Any] = dc_field(default_factory=dict)
    conversation_id: str = ""


@dataclass
class SourceItem:
    """One retrieved source shown to the user before the answer streams."""

    label: int
    tool: str
    title: str
    path: str
    doc_date: str | None = None
    url: str | None = None


@dataclass
class SourcesEvent:
    """Emitted after retrieval; carries metadata for all context chunks."""

    type: Literal["sources"] = dc_field(default="sources")
    items: list[SourceItem] = dc_field(default_factory=list)
    conversation_id: str = ""


@dataclass
class CitationEvent:
    """Emitted each time a ``[n]`` citation marker is detected in the stream."""

    type: Literal["citation"] = dc_field(default="citation")
    label: int = 0
    chunk_id: str = ""
    tool: str = ""
    title: str = ""
    path: str = ""
    heading_path: list[str] = dc_field(default_factory=list)
    doc_date: str | None = None
    url: str | None = None
    conversation_id: str = ""


@dataclass
class AbstainEvent:
    """Emitted when the pipeline decides not to answer (low relevance or no sources)."""

    type: Literal["abstain"] = dc_field(default="abstain")
    reason: str = "no_relevant_sources"
    conversation_id: str = ""


@dataclass
class CapReachedEvent:
    """Emitted when the spend guard blocks the LLM call."""

    type: Literal["cap_reached"] = dc_field(default="cap_reached")
    scope: str = "day"
    conversation_id: str = ""


@dataclass
class TokenEvent:
    """Carries a text chunk from the model (streaming delta)."""

    type: Literal["token"] = dc_field(default="token")
    text: str = ""
    conversation_id: str = ""


@dataclass
class DoneEvent:
    """Final event confirming successful completion with usage accounting."""

    type: Literal["done"] = dc_field(default="done")
    conversation_id: str = ""
    message_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    abstained: bool = False
    cache_hit: bool = False


@dataclass
class ErrorEvent:
    """Emitted when the request cannot be completed; no DoneEvent follows."""

    type: Literal["error"] = dc_field(default="error")
    code: str = "internal_error"
    detail: str = ""
    conversation_id: str = ""


SSEEvent = (
    StatusEvent
    | StepEvent
    | PlanEvent
    | SourcesEvent
    | CitationEvent
    | AbstainEvent
    | CapReachedEvent
    | TokenEvent
    | DoneEvent
    | ErrorEvent
)


def encode_sse(event: SSEEvent) -> str:
    r"""Serialise *event* to the raw SSE line format ``data: {json}\n\n``.

    Uses ``dataclasses.asdict`` so all fields — including nested dataclasses
    such as ``SourceItem`` inside ``SourcesEvent.items`` — are included in the
    JSON payload.

    Args:
        event: Any concrete SSE event dataclass.

    Returns:
        A single SSE record ending with the required double newline.
    """
    return f"data: {json.dumps(dataclasses.asdict(event))}\n\n"
