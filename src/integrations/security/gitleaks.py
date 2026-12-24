"""gitleaks secret-detection adapter (R1.4, ARCHITECTURE §6.1 step 4).

Wraps the ``gitleaks`` CLI binary in a clean Python interface that scans raw
in-memory file content via a short-lived temporary file (deleted immediately
after scanning).  Keeps no dependency on ``src.modules`` so the inward-only
layer rule (``modules -> integrations -> core``) stays intact.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from src.core.errors import IntegrationError

__all__ = [
    "GitleaksFinding",
    "GitleaksRunner",
    "parse_gitleaks_report",
]

_logger = logging.getLogger(__name__)

_SCAN_TIMEOUT_S = 30


@dataclass(frozen=True)
class GitleaksFinding:
    """A single secret match reported by ``gitleaks``."""

    path: str
    rule_id: str
    line: int | None = None


def parse_gitleaks_report(raw_json: str, logical_path: str) -> list[GitleaksFinding]:
    """Parse a ``gitleaks`` JSON report string into findings.

    Args:
        raw_json: Raw UTF-8 JSON emitted by ``gitleaks --report-format json``.
        logical_path: Repository-relative path to attach to each finding.

    Returns:
        List of :class:`GitleaksFinding` entries (empty when report is blank).
    """
    text = raw_json.strip()
    if not text or text == "null":
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IntegrationError("gitleaks", f"Invalid JSON report: {exc}") from exc

    if not isinstance(data, list):
        raise IntegrationError("gitleaks", "Expected JSON array from gitleaks report")

    findings: list[GitleaksFinding] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rule_id = str(item.get("RuleID") or item.get("rule_id") or "unknown-rule")
        raw_line = item.get("StartLine")
        line = int(raw_line) if isinstance(raw_line, int) else None
        findings.append(GitleaksFinding(path=logical_path, rule_id=rule_id, line=line))
    return findings


class GitleaksRunner:
    """Invoke the local ``gitleaks`` CLI to scan untrusted document content.

    Args:
        binary: Executable name or absolute path (defaults to ``"gitleaks"``).
        fail_if_missing: When ``True``, raise :class:`IntegrationError` if the
            binary is not installed; when ``False``, log a warning and return
            an empty list.
        timeout_s: Subprocess timeout in seconds.
    """

    def __init__(
        self,
        *,
        binary: str = "gitleaks",
        fail_if_missing: bool = False,
        timeout_s: int = _SCAN_TIMEOUT_S,
    ) -> None:
        """Configure the gitleaks binary location and missing-binary policy."""
        self._binary = binary
        self._fail_if_missing = fail_if_missing
        self._timeout_s = timeout_s

    def is_available(self) -> bool:
        """Return ``True`` if the configured ``gitleaks`` executable is found."""
        return shutil.which(self._binary) is not None

    def scan(self, path: str, content: str) -> list[GitleaksFinding]:
        """Scan *content* as if it lived at *path* and return any secret findings."""
        if not content:
            return []

        exe = shutil.which(self._binary)
        if exe is None:
            msg = f"gitleaks binary '{self._binary}' not found on PATH"
            if self._fail_if_missing:
                raise IntegrationError("gitleaks", msg)
            _logger.warning("%s; skipping secret scan for %s", msg, path)
            return []

        suffix = Path(path).suffix or ".txt"
        with tempfile.TemporaryDirectory(prefix="onestop-scan-") as tmpdir:
            target = Path(tmpdir) / f"blob{suffix}"
            report = Path(tmpdir) / "report.json"
            target.write_text(content, encoding="utf-8")

            cmd = [
                exe,
                "detect",
                "--no-git",
                "--source",
                str(target),
                "--report-format",
                "json",
                "--report-path",
                str(report),
                "--exit-code",
                "0",
                "--no-banner",
            ]
            try:
                proc = subprocess.run(  # noqa: S603
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self._timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise IntegrationError(
                    "gitleaks", f"Scan timed out after {self._timeout_s}s for {path}"
                ) from exc
            except OSError as exc:
                raise IntegrationError("gitleaks", f"Failed to execute gitleaks: {exc}") from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()[:200]
                raise IntegrationError("gitleaks", f"Scan failed (rc={proc.returncode}): {detail}")

            if not report.exists():
                # No report means no scan, which must not pass as "clean".
                raise IntegrationError("gitleaks", f"No report was written for {path}")
            return parse_gitleaks_report(report.read_text(encoding="utf-8"), path)
