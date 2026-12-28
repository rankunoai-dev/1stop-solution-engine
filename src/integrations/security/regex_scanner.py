"""Pure-Python secret scanner for development machines without gitleaks (R1.4).

It knows far fewer secret formats than gitleaks, so production never uses it.
"""

from __future__ import annotations

import re

from src.integrations.security.gitleaks import GitleaksFinding

__all__ = ["RegexSecretScanner"]

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-token", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("github-pat", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("groq-api-key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b")),
    ("google-api-key", re.compile(r"\bAIza[A-Za-z0-9_-]{35}")),
    ("openai-or-anthropic-key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
)


class RegexSecretScanner:
    """Line-by-line scanner that reports the rule and line, never the secret."""

    def scan(self, path: str, content: str) -> list[GitleaksFinding]:
        """Return one finding for each rule that matches a line of *content*."""
        return [
            GitleaksFinding(path=path, rule_id=rule_id, line=number)
            for number, line in enumerate(content.splitlines(), start=1)
            for rule_id, pattern in _RULES
            if pattern.search(line)
        ]

    def scan_batch(self, files: dict[str, str]) -> list[GitleaksFinding]:
        """Scan all *files* and return the combined findings."""
        return [hit for path, content in files.items() for hit in self.scan(path, content)]
