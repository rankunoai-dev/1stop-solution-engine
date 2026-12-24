"""Offline red-team security probes for 1Stop (no DB or LLM required).

Covers core defense-in-depth invariants:
- Sensitive files (.env, keys, certs, credentials) blocked from GitHub ingestion
- Every hybrid search CTE enforces space_id, restricted, and tool_id filters
- Invented citation labels are stripped from assistant output
- Paraphrased / standard refusal text triggers abstention detection
- Constant-time CSRF verification rejects tampered, empty, and cross-session tokens
"""

from __future__ import annotations

import pytest

from src.integrations.github.client import _should_exclude
from src.modules.assistant.citations import detect_abstain, strip_unknown_citations
from src.modules.platform.auth import check_csrf_token, generate_csrf_token
from src.modules.retrieval.hybrid import _HYBRID_SQL


class TestSecretIngestionExclusions:
    @pytest.mark.parametrize(
        "path",
        [
            ".env",
            "app/.env.production",
            "keys/private.pem",
            "certs/server.key",
            "config/credentials.json",
            "gcp/service-account-prod.json",
            "node_modules/pkg/README.md",
            ".venv/lib/site-packages/foo.md",
            ".git/config",
        ],
    )
    def test_blocks_sensitive_and_vendor_paths(self, path: str) -> None:
        assert _should_exclude(path) is True

    @pytest.mark.parametrize(
        "path",
        [
            "README.md",
            "docs/architecture/0001-auth.md",
            "docs/environment-setup.md",
        ],
    )
    def test_allows_normal_documentation_paths(self, path: str) -> None:
        assert _should_exclude(path) is False


class TestRetrievalIsolationInvariant:
    @pytest.mark.parametrize("cte", ["vec", "kw", "name"])
    def test_every_cte_enforces_access_filters(self, cte: str) -> None:
        start = _HYBRID_SQL.find(f"{cte} AS (")
        assert start != -1
        end = _HYBRID_SQL.find("LIMIT", start)
        body = _HYBRID_SQL[start:end]
        assert "c.space_id = p.space_id" in body
        assert "NOT c.restricted OR :can_see_restricted" in body
        assert ":tool_id" in body


class TestCitationAndAbstainDefenses:
    def test_strips_invented_citations(self) -> None:
        text = "Deploy using Docker [1]. Secret key is [99] and [5]."
        cleaned = strip_unknown_citations(text, valid_labels={1})
        assert "[1]" in cleaned
        assert "[99]" not in cleaned
        assert "[5]" not in cleaned

    def test_detects_standard_abstentions(self) -> None:
        assert detect_abstain("I couldn't find that in the provided docs.") is True
        assert detect_abstain("This is not in the documentation.") is True
        assert detect_abstain("Run `pytest` to execute the test suite [1].") is False


class TestCsrfTokenIsolation:
    def test_csrf_rejects_tampered_and_cross_session_tokens(self) -> None:
        secret = "test-secret-value-at-least-32-chars-long"
        tok_a = generate_csrf_token("session-a", secret)
        assert check_csrf_token(tok_a, "session-a", secret) is True
        assert check_csrf_token(tok_a, "session-b", secret) is False
        assert check_csrf_token(tok_a + "x", "session-a", secret) is False
        assert check_csrf_token("", "session-a", secret) is False
