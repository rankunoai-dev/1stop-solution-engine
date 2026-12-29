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
from src.modules.ingestion.pipeline import SyncResult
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
    def _provider(self, files: dict[str, str], versions: dict[str, str]) -> MagicMock:
        provider = MagicMock(extra_include=())
        provider.current_revision.return_value = "rev-new"
        provider.list_paths.return_value = [p for p in files if p != "1stop.yaml"]
        provider.read_file.side_effect = files.get
        provider.file_version.side_effect = versions.get
        return provider

    def test_prefetch_reads_only_indexable_files(self):
        files = {
            "1stop.yaml": "include:\n  - '**/*.md'\n",
            "README.md": "# Hello",
            "src/app.py": "x = 1",
            "docs/guide.md": "# Guide",
        }
        snap = _prefetch_provider(self._provider(files, {}), {}, "s")
        assert snap.current_revision() == "rev-new"
        assert snap.list_paths() == ["README.md", "docs/guide.md"]
        assert snap.read_file("README.md") == "# Hello"
        assert snap.read_file("1stop.yaml") == files["1stop.yaml"]
        with pytest.raises(RuntimeError):
            snap.read_file("src/app.py")

    def test_prefetch_downloads_only_changed_and_new_files(self):
        files = dict.fromkeys(["same.md", "edited.md", "new.md", "other-tool-name.md"], "text")
        versions = {"same.md": "v1", "edited.md": "v2", "new.md": "v1", "other-tool-name.md": "v1"}
        known = {"same.md": "s:v1", "edited.md": "s:v1", "other-tool-name.md": "old:v1"}
        provider = self._provider(files, versions)
        _prefetch_provider(provider, known, "s")
        read = {call.args[0] for call in provider.read_file.call_args_list}
        assert read == {"1stop.yaml", "edited.md", "new.md", "other-tool-name.md"}

    async def _sync(self, revision: str) -> list[str]:
        """Run _sync_github against a repo at *revision*; return what happened, in order."""
        source = {
            "kind": "github_repo",
            "locator": {"repo": "org/repo", "branch": "main"},
            "last_revision": "rev-1",
            "tool_name": "Bot",
        }
        events: list[str] = []
        provider = self._provider({"README.md": "# Hello"}, {})
        provider.current_revision.return_value = revision
        provider.read_file.side_effect = lambda path: events.append(f"read {path}")

        class FakeTx:
            async def __aenter__(self):
                events.append("tx_enter")
                return AsyncMock()

            async def __aexit__(self, *args):
                events.append("tx_exit")

        async def fake_sync_source(*_args, **_kwargs):
            events.append("sync_source")
            return SyncResult()

        settings = MagicMock(github_token=SecretStr("ghp_test"))
        with (
            patch("src.modules.platform.settings.get_onestop_settings", return_value=settings),
            patch("src.integrations.github.client.GitHubContentProvider", return_value=provider),
            patch("src.integrations.embeddings.fastembed_local.get_embedder"),
            patch("src.modules.platform.db.transaction", side_effect=FakeTx),
            patch("src.modules.ingestion.pipeline.load_source_hashes", return_value={}),
            patch("src.modules.ingestion.pipeline.sync_source", side_effect=fake_sync_source),
        ):
            await _sync_github(uuid.uuid4(), source)
        return events

    async def test_files_are_read_while_no_transaction_is_open(self):
        assert await self._sync("rev-2") == [
            *("tx_enter", "tx_exit"),
            *("read 1stop.yaml", "read README.md"),
            *("tx_enter", "sync_source", "tx_exit"),
        ]

    async def test_unchanged_revision_needs_no_transaction(self):
        assert await self._sync("rev-1") == []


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

    async def test_source_without_a_place_fails(self):
        settings = MagicMock(gdrive_service_account_json_b64=SecretStr("key"))
        with (
            patch("src.modules.platform.settings.get_onestop_settings", return_value=settings),
            pytest.raises(ValueError, match="file_id"),
        ):
            await _sync_drive_folder(uuid.uuid4(), {"kind": "drive_file", "locator": {}})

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
