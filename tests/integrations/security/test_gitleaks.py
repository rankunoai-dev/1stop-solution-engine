"""Unit tests for the gitleaks secret-scanning adapter."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.core.errors import IntegrationError
from src.integrations.security.gitleaks import (
    GitleaksFinding,
    GitleaksRunner,
    parse_gitleaks_report,
)
from src.integrations.security.regex_scanner import RegexSecretScanner


class TestParseGitleaksReport:
    def test_empty_and_null_reports_return_empty_list(self) -> None:
        assert parse_gitleaks_report("", {"0.md": "a.md"}) == []
        assert parse_gitleaks_report("   ", {"0.md": "a.md"}) == []
        assert parse_gitleaks_report("null", {"0.md": "a.md"}) == []
        assert parse_gitleaks_report("[]", {"0.md": "a.md"}) == []

    def test_parses_findings_with_logical_path(self) -> None:
        raw = json.dumps(
            [
                {"RuleID": "aws-access-token", "StartLine": 12, "File": "files/0.md"},
                {"RuleID": "generic-api-key", "StartLine": 3, "File": "C:\\files\\0.md"},
            ]
        )
        findings = parse_gitleaks_report(raw, {"0.md": "docs/config.md"})
        assert findings == [
            GitleaksFinding(path="docs/config.md", rule_id="aws-access-token", line=12),
            GitleaksFinding(path="docs/config.md", rule_id="generic-api-key", line=3),
        ]

    def test_invalid_json_raises_integration_error(self) -> None:
        with pytest.raises(IntegrationError, match="Invalid JSON"):
            parse_gitleaks_report("{not-json", {})

    def test_non_list_json_raises_integration_error(self) -> None:
        with pytest.raises(IntegrationError, match="Expected JSON array"):
            parse_gitleaks_report('{"RuleID": "x"}', {})

    def test_finding_without_a_known_file_is_an_error(self) -> None:
        with pytest.raises(IntegrationError, match="does not name"):
            parse_gitleaks_report('[{"RuleID": "x", "File": "other.md"}]', {"0.md": "a.md"})


class TestGitleaksRunner:
    def test_empty_content_returns_no_findings_without_running(self) -> None:
        runner = GitleaksRunner()
        with patch("src.integrations.security.gitleaks.subprocess.run") as mock_run:
            assert runner.scan("docs/empty.md", "") == []
        mock_run.assert_not_called()

    def test_missing_binary_raises(self) -> None:
        runner = GitleaksRunner()
        with (
            patch("src.integrations.security.gitleaks.shutil.which", return_value=None),
            pytest.raises(IntegrationError, match="not found"),
        ):
            runner.scan("docs/a.md", "hello")

    def test_invokes_gitleaks_and_reads_report(self) -> None:
        runner = GitleaksRunner()

        def fake_run(cmd, **_kwargs):
            report_path = Path(cmd[cmd.index("--report-path") + 1])
            report_path.write_text(
                json.dumps([{"RuleID": "github-pat", "StartLine": 7, "File": "0.md"}]),
                encoding="utf-8",
            )
            return MagicMock(returncode=0, stderr="", stdout="")

        with (
            patch(
                "src.integrations.security.gitleaks.shutil.which",
                return_value="/usr/local/bin/gitleaks",
            ),
            patch("src.integrations.security.gitleaks.subprocess.run", side_effect=fake_run),
        ):
            findings = runner.scan("docs/token.md", "ghp_secret")

        assert findings == [GitleaksFinding(path="docs/token.md", rule_id="github-pat", line=7)]

    def test_missing_report_is_not_treated_as_clean(self) -> None:
        done = MagicMock(returncode=0, stdout="", stderr="")
        with (
            patch("src.integrations.security.gitleaks.shutil.which", return_value="gitleaks"),
            patch("src.integrations.security.gitleaks.subprocess.run", return_value=done),
            pytest.raises(IntegrationError, match="No report"),
        ):
            GitleaksRunner().scan("a.md", "text")

    def test_timeout_raises_integration_error(self) -> None:
        runner = GitleaksRunner(timeout_s=5)
        with (
            patch(
                "src.integrations.security.gitleaks.shutil.which",
                return_value="/usr/local/bin/gitleaks",
            ),
            patch(
                "src.integrations.security.gitleaks.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="gitleaks", timeout=5),
            ),
            pytest.raises(IntegrationError, match="timed out"),
        ):
            runner.scan("docs/slow.md", "content")

    def test_nonzero_exit_raises_integration_error(self) -> None:
        runner = GitleaksRunner()
        with (
            patch(
                "src.integrations.security.gitleaks.shutil.which",
                return_value="/usr/local/bin/gitleaks",
            ),
            patch(
                "src.integrations.security.gitleaks.subprocess.run",
                return_value=MagicMock(returncode=2, stderr="bad flag", stdout=""),
            ),
            pytest.raises(IntegrationError, match="rc=2"),
        ):
            runner.scan("docs/bad.md", "content")

    def test_batch_uses_one_process_and_numbered_names(self) -> None:
        seen: list[dict[str, str]] = []

        def fake_run(cmd, **_kwargs):
            source = Path(cmd[cmd.index("--source") + 1])
            seen.append({f.name: f.read_text(encoding="utf-8") for f in source.iterdir()})
            Path(cmd[cmd.index("--report-path") + 1]).write_text(
                json.dumps([{"RuleID": "github-pat", "StartLine": 1, "File": "2.md"}]),
                encoding="utf-8",
            )
            assert "--ignore-gitleaks-allow" in cmd
            return MagicMock(returncode=0, stderr="", stdout="")

        files = {"../../escape.md": "a", ".gitleaks.toml": "b", "docs/key.md": "c", "e.md": ""}
        with (
            patch("src.integrations.security.gitleaks.shutil.which", return_value="gitleaks"),
            patch("src.integrations.security.gitleaks.subprocess.run", side_effect=fake_run),
        ):
            findings = GitleaksRunner().scan_batch(files)

        assert seen == [{"0.md": "a", "1.toml": "b", "2.md": "c"}]
        assert [f.path for f in findings] == ["docs/key.md"]


class TestRegexSecretScanner:
    def test_reports_rule_and_line_only(self) -> None:
        token = "ghp_" + "a1B2" * 9
        hits = RegexSecretScanner().scan_batch({"ok.md": "hello", "bad.md": f"x\n{token}\n"})
        assert hits == [GitleaksFinding(path="bad.md", rule_id="github-pat", line=2)]
