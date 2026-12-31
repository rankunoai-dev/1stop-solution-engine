"""Unit tests for src.modules.ingestion.onestop_yaml."""

from __future__ import annotations

import pytest

from src.modules.ingestion.onestop_yaml import OneStopYaml, ParseError


class TestFromText:
    def test_empty_yaml_uses_defaults(self):
        cfg = OneStopYaml.from_text("")
        assert "**/*.md" in cfg.include
        assert cfg.exclude == []
        assert cfg.authoritative == []
        assert cfg.restricted == []
        assert cfg.routes == {}
        assert cfg.stable is None

    def test_full_config_parses_correctly(self):
        yaml_text = """
include:
  - "**/*.md"
  - openapi.yaml
exclude:
  - ".git/**"
  - "node_modules/**"
authoritative:
  - "docs/adr/*.md"
restricted:
  - "docs/internal/**"
routes:
  audit: "/tools/audit"
  export: "/tools/export"
stable: true
"""
        cfg = OneStopYaml.from_text(yaml_text)
        assert "**/*.md" in cfg.include
        assert "openapi.yaml" in cfg.include
        assert ".git/**" in cfg.exclude
        assert "docs/adr/*.md" in cfg.authoritative
        assert "docs/internal/**" in cfg.restricted
        assert cfg.routes == {"audit": "/tools/audit", "export": "/tools/export"}
        assert cfg.stable is True

    def test_invalid_routes_or_stable_raises_parse_error(self):
        with pytest.raises(ParseError, match="validation failed"):
            OneStopYaml.from_text("routes:\n  - not-a-mapping\n")
        with pytest.raises(ParseError, match="validation failed"):
            OneStopYaml.from_text("stable: not-a-bool\n")

    def test_unknown_key_raises_parse_error(self):
        with pytest.raises(ParseError, match="validation failed"):
            OneStopYaml.from_text("unknown_key: value\n")

    def test_invalid_yaml_raises_parse_error(self):
        with pytest.raises(ParseError, match="invalid YAML"):
            OneStopYaml.from_text("key: [unclosed")

    def test_scalar_yaml_raises_parse_error(self):
        with pytest.raises(ParseError, match="must be a YAML mapping"):
            OneStopYaml.from_text("- item1\n- item2\n")

    def test_partial_override_keeps_other_defaults(self):
        cfg = OneStopYaml.from_text("exclude:\n  - secret.md\n")
        assert "**/*.md" in cfg.include  # default kept
        assert cfg.exclude == ["secret.md"]


class TestShouldIndex:
    def test_default_includes_markdown(self):
        cfg = OneStopYaml.from_text("")
        assert cfg.should_index("README.md")
        assert cfg.should_index("docs/guide.md")
        assert cfg.should_index("deep/nested/dir/file.md")

    def test_default_includes_rst(self):
        cfg = OneStopYaml.from_text("")
        assert cfg.should_index("docs/reference.rst")

    def test_default_includes_openapi(self):
        cfg = OneStopYaml.from_text("")
        assert cfg.should_index("openapi.yaml")
        assert cfg.should_index("openapi.json")

    def test_default_excludes_python_files(self):
        cfg = OneStopYaml.from_text("")
        assert not cfg.should_index("src/main.py")

    def test_exclusion_overrides_inclusion(self):
        cfg = OneStopYaml.from_text("include:\n  - '**/*.md'\nexclude:\n  - 'CHANGELOG.md'\n")
        assert cfg.should_index("README.md")
        assert not cfg.should_index("CHANGELOG.md")

    def test_glob_star_star_matches_nested(self):
        cfg = OneStopYaml.from_text("include:\n  - '**/*.md'\nexclude: []\n")
        assert cfg.should_index("a/b/c/d.md")

    def test_exact_path_in_exclude(self):
        cfg = OneStopYaml.from_text("include:\n  - '**/*.md'\nexclude:\n  - 'docs/private/*.md'\n")
        assert not cfg.should_index("docs/private/secret.md")
        assert cfg.should_index("docs/public/guide.md")


class TestIsAuthoritative:
    def test_matching_pattern_returns_true(self):
        cfg = OneStopYaml.from_text("authoritative:\n  - 'docs/adr/*.md'\n")
        assert cfg.is_authoritative("docs/adr/0001-some-decision.md")

    def test_non_matching_returns_false(self):
        cfg = OneStopYaml.from_text("authoritative:\n  - 'docs/adr/*.md'\n")
        assert not cfg.is_authoritative("docs/guides/setup.md")

    def test_empty_authoritative_always_false(self):
        cfg = OneStopYaml.from_text("")
        assert not cfg.is_authoritative("docs/adr/0001.md")


class TestIsRestricted:
    def test_matching_pattern_returns_true(self):
        cfg = OneStopYaml.from_text("restricted:\n  - 'docs/internal/**'\n")
        assert cfg.is_restricted("docs/internal/finance/notes.md")

    def test_non_matching_returns_false(self):
        cfg = OneStopYaml.from_text("restricted:\n  - 'docs/internal/**'\n")
        assert not cfg.is_restricted("docs/public/readme.md")

    def test_empty_restricted_always_false(self):
        cfg = OneStopYaml.from_text("")
        assert not cfg.is_restricted("anything.md")


class TestGlobEdgeCases:
    def test_double_star_at_start_matches_root_level(self):
        """**/*.md must match a file at the repo root (no leading directory)."""
        cfg = OneStopYaml.from_text("")
        assert cfg.should_index("README.md")

    def test_double_star_slash_matches_deep(self):
        cfg = OneStopYaml.from_text("authoritative:\n  - '**/*.md'\n")
        assert cfg.is_authoritative("a/b/c/d/e.md")

    def test_exact_filename_pattern(self):
        cfg = OneStopYaml.from_text("exclude:\n  - 'CHANGELOG.md'\n")
        assert not cfg.should_index("CHANGELOG.md")
        # A nested CHANGELOG is not excluded by a non-** pattern
        assert cfg.should_index("docs/CHANGELOG.md")


@pytest.mark.parametrize(
    ("path", "indexed"),
    [
        ("Plans/REPORT.PDF", True),
        ("a.docx", True),
        ("deck.pptx", True),
        ("tools.xlsx", True),
        ("docs/notes.txt", True),
        ("requirements.txt", False),
        ("old.doc", False),
    ],
)
def test_default_file_types(path: str, indexed: bool) -> None:
    assert OneStopYaml().should_index(path) is indexed


def test_index_document_needs_no_include_pattern() -> None:
    cfg = OneStopYaml(include=["docs/**"], exclude=[])
    assert cfg.should_index("1stop.md")
    assert cfg.should_index("1Stop.docx")
    assert not cfg.should_index("sub/1stop.md")
    assert not cfg.should_index("1stop.yaml")
    assert not OneStopYaml(exclude=["1stop.md"]).should_index("1stop.md")
