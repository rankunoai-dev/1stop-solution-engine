"""gitleaks secret-detection adapter (R1.4, ARCHITECTURE §6.1 step 4).

Wraps the ``gitleaks`` CLI binary in a clean Python interface that scans raw
in-memory file content via a short-lived temporary file (deleted immediately
after scanning).  Keeps no dependency on ``src.modules`` so the inward-only
layer rule (``modules -> integrations -> core``) stays intact.
"""

from __future__ import annotations

import json
import logging
import re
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


def parse_gitleaks_report(raw_json: str, names: dict[str, str]) -> list[GitleaksFinding]:
    """Parse a ``gitleaks`` JSON report string into findings.

    Args:
        raw_json: Raw UTF-8 JSON emitted by ``gitleaks --report-format json``.
        names: Scanned file name -> repository path to attach to its findings.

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
        name = re.split(r"[\\/]", str(item.get("File") or ""))[-1]
        if name not in names:
            # Which file is dirty is unknown, so none of them can pass as clean.
            raise IntegrationError("gitleaks", "Finding does not name a scanned file")
        findings.append(GitleaksFinding(path=names[name], rule_id=rule_id, line=line))
    return findings


class GitleaksRunner:
    """Invoke the local ``gitleaks`` CLI to scan untrusted document content.

    Fails closed: a missing binary, a timeout, or a missing report raises
    :class:`IntegrationError`, so nothing is stored unscanned.

    Args:
        binary: Executable name or absolute path (defaults to ``"gitleaks"``).
        timeout_s: Subprocess timeout in seconds for one batch.
    """

    def __init__(self, *, binary: str = "gitleaks", timeout_s: int = _SCAN_TIMEOUT_S) -> None:
        """Configure the gitleaks binary location and time limit."""
        self._binary = binary
        self._timeout_s = timeout_s

    def is_available(self) -> bool:
        """Return ``True`` if the configured ``gitleaks`` executable is found."""
        return shutil.which(self._binary) is not None

    def scan(self, path: str, content: str) -> list[GitleaksFinding]:
        """Scan *content* as if it lived at *path* and return any secret findings."""
        return self.scan_batch({path: content})

    def scan_batch(self, files: dict[str, str]) -> list[GitleaksFinding]:
        """Scan all *files* (``{path: content}``) with one gitleaks process.

        Files are stored under numbered names.  Repository paths never reach the
        disk, so a hostile path cannot escape the folder and a repository cannot
        switch the scan off with its own ``.gitleaks.toml``.
        """
        files = {path: content for path, content in files.items() if content}
        if not files:
            return []

        exe = shutil.which(self._binary)
        if exe is None:
            raise IntegrationError("gitleaks", f"gitleaks binary '{self._binary}' not found")

        with tempfile.TemporaryDirectory(prefix="onestop-scan-") as tmpdir:
            source = Path(tmpdir) / "files"
            source.mkdir()
            report = Path(tmpdir) / "report.json"
            names: dict[str, str] = {}
            for i, (path, content) in enumerate(files.items()):
                name = f"{i}{_safe_suffix(path)}"
                names[name] = path
                (source / name).write_text(content, encoding="utf-8", errors="replace")

            cmd = [
                exe,
                "detect",
                "--no-git",
                "--source",
                str(source),
                "--report-format",
                "json",
                "--report-path",
                str(report),
                "--exit-code",
                "0",
                "--no-banner",
                # A comment inside a document must not switch the scan off.
                "--ignore-gitleaks-allow",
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
                    "gitleaks", f"Scan of {len(files)} file(s) timed out after {self._timeout_s}s"
                ) from exc
            except OSError as exc:
                raise IntegrationError("gitleaks", f"Failed to execute gitleaks: {exc}") from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()[:200]
                raise IntegrationError("gitleaks", f"Scan failed (rc={proc.returncode}): {detail}")

            if not report.exists():
                # No report means no scan, which must not pass as "clean".
                raise IntegrationError("gitleaks", "No report was written")
            return parse_gitleaks_report(report.read_text(encoding="utf-8"), names)


def _safe_suffix(path: str) -> str:
    """Return the file extension when it is plain text, else ``.txt``."""
    suffix = Path(path).suffix
    return suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix) else ".txt"
