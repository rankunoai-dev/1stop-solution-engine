"""Unit tests for src.modules.ingestion.sync.

Covers job-kind constants, handler registration, and enqueue helper without
a real database.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from src.core.config import Environment
from src.core.errors import ConfigurationError
from src.integrations.gdrive.folder import GDriveContentProvider
from src.integrations.security.gitleaks import GitleaksRunner
from src.integrations.security.regex_scanner import RegexSecretScanner
from src.modules.ingestion.sync import (
    SYNC_SOURCE_KIND,
    _build_scanner,
    _prefetch_provider,
    _sync_drive_folder,
    _sync_github,
    enqueue_sync_source,
    register_handlers,
)
from src.modules.platform import jobs


def _conn_without_pending_job() -> AsyncMock:
    conn = AsyncMock()
    conn.execute.return_value = MagicMock(scalar_one_or_none=MagicMock(return_value=None))
    return conn


class TestSyncConstants:
    def test_kind_is_string(self):
        assert isinstance(SYNC_SOURCE_KIND, str)

    def test_kind_has_expected_prefix(self):
        assert SYNC_SOURCE_KIND.startswith("ingestion.")

    def test_kind_value(self):
        assert SYNC_SOURCE_KIND == "ingestion.sync_source"


class TestRegisterHandlers:
    def test_registers_sync_source_kind(self):
        jobs.clear_handlers()
        register_handlers()
        assert SYNC_SOURCE_KIND in jobs._HANDLERS  # noqa: SLF001
        jobs.clear_handlers()

    def test_handler_is_callable(self):
        jobs.clear_handlers()
        register_handlers()
        handler = jobs._HANDLERS[SYNC_SOURCE_KIND]  # noqa: SLF001
        assert callable(handler)
        jobs.clear_handlers()

    def test_register_idempotent(self):
        jobs.clear_handlers()
        register_handlers()
        register_handlers()
        assert SYNC_SOURCE_KIND in jobs._HANDLERS  # noqa: SLF001
        jobs.clear_handlers()


class TestEnqueueSyncSource:
    async def test_calls_jobs_enqueue_with_source_id(self):
        """enqueue_sync_source delegates to jobs.enqueue with the right payload."""
        source_id = uuid.uuid4()
        expected_job_id = uuid.uuid4()
        conn = _conn_without_pending_job()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=expected_job_id
        ) as mock_enqueue:
            result = await enqueue_sync_source(conn, source_id)

        assert result == expected_job_id
        mock_enqueue.assert_called_once()
        call_args = mock_enqueue.call_args
        assert call_args.args[1] == SYNC_SOURCE_KIND
        assert call_args.args[2] == {"source_id": str(source_id)}

    async def test_idempotency_key_contains_source_id(self):
        source_id = uuid.uuid4()
        conn = _conn_without_pending_job()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=uuid.uuid4()
        ) as mock_enqueue:
            await enqueue_sync_source(conn, source_id)

        key = mock_enqueue.call_args.kwargs["idempotency_key"]
        assert str(source_id) in key

    async def test_repeated_enqueue_without_revision_uses_distinct_keys(self):
        source_id = uuid.uuid4()
        conn = _conn_without_pending_job()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=uuid.uuid4()
        ) as mock_enqueue:
            await enqueue_sync_source(conn, source_id)
            await enqueue_sync_source(conn, source_id)

        key1 = mock_enqueue.call_args_list[0].kwargs["idempotency_key"]
        key2 = mock_enqueue.call_args_list[1].kwargs["idempotency_key"]
        assert key1 != key2
        assert str(source_id) in key1
        assert str(source_id) in key2

    async def test_enqueue_with_revision_uses_deterministic_key(self):
        source_id = uuid.uuid4()
        conn = _conn_without_pending_job()

        with patch(
            "src.modules.ingestion.sync.jobs.enqueue", return_value=uuid.uuid4()
        ) as mock_enqueue:
            await enqueue_sync_source(conn, source_id, revision="abc123")
            await enqueue_sync_source(conn, source_id, revision="abc123")

        key1 = mock_enqueue.call_args_list[0].kwargs["idempotency_key"]
        key2 = mock_enqueue.call_args_list[1].kwargs["idempotency_key"]
        assert key1 == key2 == f"sync:{source_id}:abc123"


class TestPrefetchAndOffTransactionSync:
    def test_prefetch_skips_when_revision_matches(self):
        provider = MagicMock()
        provider.current_revision.return_value = "rev-same"
        assert _prefetch_provider(provider, "rev-same") is None
        provider.list_paths.assert_not_called()
        provider.read_file.assert_not_called()

    def test_prefetch_reads_only_indexable_files(self):
        provider = MagicMock()
        provider.current_revision.return_value = "rev-new"
        provider.list_paths.return_value = ["README.md", "src/app.py", "docs/guide.md"]
        files = {
            "1stop.yaml": "include:\n  - '**/*.md'\n",
            "README.md": "# Hello",
            "docs/guide.md": "# Guide",
        }
        provider.read_file.side_effect = lambda p: files.get(p)

        snap = _prefetch_provider(provider, "rev-old")
        assert snap is not None
        assert snap.current_revision() == "rev-new"
        assert snap.list_paths() == ["README.md", "docs/guide.md"]
        assert snap.read_file("README.md") == "# Hello"
        assert snap.read_file("src/app.py") is None
        assert snap.read_file("1stop.yaml") == files["1stop.yaml"]

    async def test_sync_github_prefetches_before_opening_transaction(self):
        source_id = uuid.uuid4()
        source = {
            "kind": "github_repo",
            "locator": {"repo": "org/repo", "branch": "main"},
            "last_revision": "rev-1",
        }
        events: list[str] = []

        fake_settings = MagicMock()
        fake_settings.github_token = SecretStr("ghp_test")

        fake_prefetched = MagicMock()
        fake_result = MagicMock(
            files_new_version=1,
            files_unchanged=0,
            files_deleted=0,
            files_quarantined=0,
        )

        async def fake_to_thread(fn, *args, **kwargs):
            events.append("prefetch")
            return fake_prefetched

        class FakeTx:
            async def __aenter__(self):
                events.append("tx_enter")
                return AsyncMock()

            async def __aexit__(self, *args):
                events.append("tx_exit")
                return False

        async def fake_sync_source(conn, sid, prov, emb, **_kwargs):
            events.append("sync_source")
            assert prov is fake_prefetched
            return fake_result

        with (
            patch(
                "src.modules.platform.settings.get_onestop_settings",
                return_value=fake_settings,
            ),
            patch("src.integrations.github.client.GitHubContentProvider"),
            patch("src.integrations.embeddings.fastembed_local.get_embedder"),
            patch("src.modules.ingestion.sync.asyncio.to_thread", side_effect=fake_to_thread),
            patch("src.modules.platform.db.transaction", side_effect=lambda: FakeTx()),
            patch("src.modules.ingestion.pipeline.sync_source", side_effect=fake_sync_source),
        ):
            await _sync_github(source_id, source)

        assert events == ["prefetch", "tx_enter", "sync_source", "tx_exit"]

    async def test_sync_github_skips_transaction_when_revision_unchanged(self):
        source_id = uuid.uuid4()
        source = {
            "kind": "github_repo",
            "locator": {"repo": "org/repo", "branch": "main"},
            "last_revision": "rev-same",
        }
        fake_settings = MagicMock()
        fake_settings.github_token = SecretStr("ghp_test")

        with (
            patch(
                "src.modules.platform.settings.get_onestop_settings",
                return_value=fake_settings,
            ),
            patch("src.integrations.github.client.GitHubContentProvider"),
            patch(
                "src.modules.ingestion.sync.asyncio.to_thread",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch("src.modules.platform.db.transaction") as mock_tx,
        ):
            await _sync_github(source_id, source)

        mock_tx.assert_not_called()


class TestBuildScanner:
    def _scanner(self, environment: Environment, *, installed: bool) -> object:
        settings = MagicMock(environment=environment)
        with patch(
            "src.integrations.security.gitleaks.shutil.which",
            return_value="gitleaks" if installed else None,
        ):
            return _build_scanner(settings)

    def test_gitleaks_is_used_when_installed(self):
        assert isinstance(self._scanner(Environment.DEVELOPMENT, installed=True), GitleaksRunner)

    def test_production_never_falls_back(self):
        assert isinstance(self._scanner(Environment.PRODUCTION, installed=False), GitleaksRunner)

    def test_development_falls_back_to_the_simple_scanner(self):
        assert isinstance(
            self._scanner(Environment.DEVELOPMENT, installed=False), RegexSecretScanner
        )


class TestSyncDriveFolder:
    async def test_missing_key_fails_the_job(self):
        settings = MagicMock(gdrive_service_account_json_b64=None)
        source = {"kind": "drive_file", "locator": {"folder_id": "folder-12345"}}
        with (
            patch("src.modules.platform.settings.get_onestop_settings", return_value=settings),
            pytest.raises(ConfigurationError, match="GDRIVE_SERVICE_ACCOUNT_JSON_B64"),
        ):
            await _sync_drive_folder(uuid.uuid4(), source)

    async def test_folder_is_read_and_passed_to_the_pipeline(self):
        settings = MagicMock(gdrive_service_account_json_b64=SecretStr("key"))
        source_id = uuid.uuid4()
        source = {"kind": "drive_file", "locator": {"folder_id": "folder-12345"}}
        with (
            patch("src.modules.platform.settings.get_onestop_settings", return_value=settings),
            patch("src.integrations.gdrive.client.GoogleDriveClient") as client_cls,
            patch("src.modules.ingestion.sync._run_sync", new_callable=AsyncMock) as run,
        ):
            await _sync_drive_folder(source_id, source)
        client_cls.assert_called_once_with("key")
        sid, _, provider, _ = run.await_args.args
        assert sid == source_id
        assert isinstance(provider, GDriveContentProvider)
