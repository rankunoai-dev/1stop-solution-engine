"""Unit tests for catalog.extract (R1.11)."""

from __future__ import annotations

from src.modules.catalog.extract import extract_from_manifest
from src.modules.catalog.schemas import CardFieldEvidence, ToolCard


class TestExtractFromManifest:
    def test_full_manifest_populates_card(self) -> None:
        manifest: dict[str, object] = {
            "stack": "Python 3.11",
            "entry_points": ["src/cli.py", "src/main.py"],
            "capabilities": ["search", "index"],
        }
        card, evidence = extract_from_manifest(manifest)

        assert card.stack == "Python 3.11"
        assert card.entry_points == ["src/cli.py", "src/main.py"]
        assert card.capabilities == ["search", "index"]

    def test_full_manifest_populates_evidence(self) -> None:
        manifest: dict[str, object] = {
            "stack": "Node 20",
            "entry_points": ["index.js"],
            "capabilities": ["export"],
        }
        _, evidence = extract_from_manifest(manifest)

        assert evidence.stack == "1stop.yaml:stack"
        assert evidence.entry_points == "1stop.yaml:entry_points"
        assert evidence.capabilities == "1stop.yaml:capabilities"

    def test_empty_manifest_returns_empty_card(self) -> None:
        card, evidence = extract_from_manifest({})

        assert card.stack == ""
        assert card.entry_points == []
        assert card.capabilities == []
        assert evidence.stack == ""
        assert evidence.entry_points == ""
        assert evidence.capabilities == ""

    def test_non_list_entry_points_falls_back_to_empty(self) -> None:
        manifest: dict[str, object] = {"entry_points": "single_file.py"}
        card, _ = extract_from_manifest(manifest)

        assert card.entry_points == []

    def test_other_llm_fields_left_at_defaults(self) -> None:
        manifest: dict[str, object] = {"stack": "Go 1.21"}
        card, _ = extract_from_manifest(manifest)

        assert card.problem == ""
        assert card.inputs == ""
        assert card.outputs == ""
        assert card.how_to_run == ""
        assert card.guardrails == []
        assert card.limitations == []

    def test_returns_toolcard_and_evidence_instances(self) -> None:
        card, evidence = extract_from_manifest({})
        assert isinstance(card, ToolCard)
        assert isinstance(evidence, CardFieldEvidence)
