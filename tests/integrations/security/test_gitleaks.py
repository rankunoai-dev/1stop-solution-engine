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


class TestParseGitleaksReport:
    def test_empty_and_null_reports_return_empty_list(self) -> None:
        assert parse_gitleaks_report("", "a.md") == []
        assert parse_gitleaks_report("   ", "a.md") == []
        assert parse_gitleaks_report("null", "a.md") == []
        assert parse_gitleaks_report("[]", "a.md") == []

    def test_parses_findings_with_logical_path(self) -> None:
        raw = json.dumps(
            [
                {"RuleID": "aws-access-token", "StartLine": 12, "File": "blob.md"},
                {"RuleID": "generic-api-key", "StartLine": 3},
            ]
        )
        findings = parse_gitleaks_report(raw, "docs/config.md")
        assert findings == [
            GitleaksFinding(path="docs/config.md", rule_id="aws-access-token", line=12),
            GitleaksFinding(path="docs/config.md", rule_id="generic-api-key", line=3),
        ]

    def test_invalid_json_raises_integration_error(self) -> None:
        with pytest.raises(IntegrationError, match="Invalid JSON"):
            parse_gitleaks_report("{not-json", "a.md")

    def test_non_list_json_raises_integration_error(self) -> None:
        with pytest.raises(IntegrationError, match="Expected JSON array"):
            parse_gitleaks_report('{"RuleID": "x"}', "a.md")


class TestGitleaksRunner:
    def test_empty_content_returns_no_findings_without_running(self) -> None:
        runner = GitleaksRunner(fail_if_missing=True)
        with patch("src.integrations.security.gitleaks.subprocess.run") as mock_run:
            assert runner.scan("docs/empty.md", "") == []
        mock_run.assert_not_called()

    def test_missing_binary_warns_when_fail_if_missing_false(self) -> None:
        runner = GitleaksRunner(fail_if_missing=False)
        with patch("src.integrations.security.gitleaks.shutil.which", return_value=None):
            assert runner.scan("docs/a.md", "hello") == []

    def test_missing_binary_raises_when_fail_if_missing_true(self) -> None:
        runner = GitleaksRunner(fail_if_missing=True)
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
                json.dumps([{"RuleID": "github-pat", "StartLine": 7}]),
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
