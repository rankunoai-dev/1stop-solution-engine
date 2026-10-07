"""Deterministic fact extraction from a 1stop.yaml manifest (R1.11).

No LLM call; only reads the manifest dict that ``OneStopYaml.from_text``
produces or a raw ``dict`` from tests.  Returns a ``(ToolCard, CardFieldEvidence)``
pair.  Fields not present in the manifest are left at their default empty values.
"""

from __future__ import annotations

from src.modules.catalog.schemas import CardFieldEvidence, ToolCard

__all__ = ["extract_from_manifest"]


def extract_from_manifest(
    manifest: dict[str, object],
) -> tuple[ToolCard, CardFieldEvidence]:
    """Pull deterministic fields from *manifest*.

    Args:
        manifest: A plain dict as read from ``1stop.yaml`` (via
            ``OneStopYaml.raw`` or ``yaml.safe_load``).

    Returns:
        A ``(ToolCard, CardFieldEvidence)`` pair.  Only the fields that have
        a manifest key are populated; the rest are empty.
    """
    raw_stack = manifest.get("stack", "")
    stack = str(raw_stack) if raw_stack else ""

    raw_entry = manifest.get("entry_points", [])
    entry_points = [str(e) for e in raw_entry] if isinstance(raw_entry, list) else []

    raw_caps = manifest.get("capabilities", [])
    capabilities = [str(c) for c in raw_caps] if isinstance(raw_caps, list) else []

    card = ToolCard(stack=stack, entry_points=entry_points, capabilities=capabilities)
    evidence = CardFieldEvidence(
        stack="1stop.yaml:stack" if stack else "",
        entry_points="1stop.yaml:entry_points" if entry_points else "",
        capabilities="1stop.yaml:capabilities" if capabilities else "",
    )
    return card, evidence
