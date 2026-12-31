"""Tests for GitHubContentProvider (R1.3).

Covers:
  - current_revision: happy path, SHA caching, 404/403 errors
  - list_paths: blob selection, security exclusions, per-file size limits
  - read_file: happy path, 404/403 handling, security gate on direct calls,
    binary skip, per-file size limit, download limit
  - _request: retry on 5xx, no retry on 403/404
"""

from __future__ import annotations

import base64

import httpx
import pytest
import respx

from src.core.errors import IntegrationError
from src.integrations.github.client import (
    _REGISTRY,
    GitHubContentProvider,
    Repository,
    list_repositories,
)

__all__ = []

REPO = "acme/docs"
BRANCH = "main"
SHA = "abc123def456abc123def456abc123def456abc1"
BASE = "https://api.github.com"

COMMITS_URL = f"{BASE}/repos/{REPO}/commits/{BRANCH}"
TREE_URL = f"{BASE}/repos/{REPO}/git/trees/{SHA}"


def _b64(text: str) -> str:
    """Base64-encode text the same way GitHub API does."""
    return base64.b64encode(text.encode()).decode()


def _contents_url(path: str) -> str:
    return f"{BASE}/repos/{REPO}/contents/{path}"


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Each test gets a fresh token bucket so rate-limit waits never occur."""
    _REGISTRY.reset()
    yield
    _REGISTRY.reset()


@pytest.fixture
def provider():
    return GitHubContentProvider(token="ghp_test_token", repo=REPO, branch=BRANCH)


def _commits_mock(sha: str = SHA) -> httpx.Response:
    return httpx.Response(200, json={"sha": sha})


def _tree_mock(items: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"truncated": False, "tree": items})


def _blob(path: str, size: int = 100) -> dict:
    return {"type": "blob", "path": path, "size": size}


def _tree_entry(path: str) -> dict:
    return {"type": "tree", "path": path, "size": 0}


def _file_response(content: str, size: int | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "encoding": "base64",
            "size": size if size is not None else len(content.encode()),
            "content": _b64(content),
        },
    )


# ---------------------------------------------------------------------------
# current_revision
# ---------------------------------------------------------------------------


class TestCurrentRevision:
    def test_returns_sha_from_api(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            respx.get(COMMITS_URL).mock(return_value=_commits_mock())
            assert provider.current_revision() == SHA

    def test_caches_sha_avoids_second_call(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            route = respx.get(COMMITS_URL).mock(return_value=_commits_mock())
            provider.current_revision()
            provider.current_revision()
            assert route.call_count == 1

    def test_404_raises_integration_error(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            respx.get(COMMITS_URL).mock(return_value=httpx.Response(404))
            with pytest.raises(IntegrationError, match="not found"):
                provider.current_revision()

    def test_401_names_the_token_and_is_not_retried(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            route = respx.get(COMMITS_URL).mock(return_value=httpx.Response(401))
            with pytest.raises(PermissionError, match="GITHUB_TOKEN"):
                provider.current_revision()
            assert route.call_count == 1

    def test_no_token_sends_no_authorization_header(self) -> None:
        with respx.mock:
            route = respx.get(COMMITS_URL).mock(return_value=_commits_mock())
            GitHubContentProvider(token=None, repo=REPO, branch=BRANCH).current_revision()
            assert "authorization" not in route.calls.last.request.headers

    def test_403_raises_integration_error(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            respx.get(COMMITS_URL).mock(return_value=httpx.Response(403, text="Forbidden"))
            with pytest.raises(IntegrationError, match="forbidden"):
                provider.current_revision()


# ---------------------------------------------------------------------------
# list_paths
# ---------------------------------------------------------------------------


class TestListPaths:
    def _setup(self, tree_items: list[dict]):
        respx.get(COMMITS_URL).mock(return_value=_commits_mock())
        respx.get(TREE_URL).mock(return_value=_tree_mock(tree_items))

    def test_returns_blob_paths_only(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("README.md", 500),
                    _blob("docs/guide.md", 800),
                    _tree_entry("docs"),
                ]
            )
            assert provider.list_paths() == ["README.md", "docs/guide.md"]

    def test_excludes_env_files(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob(".env", 100),
                    _blob(".env.production", 100),
                    _blob("config/.env.local", 100),
                    _blob("README.md", 500),
                ]
            )
            paths = provider.list_paths()
            assert ".env" not in paths
            assert ".env.production" not in paths
            assert "config/.env.local" not in paths
            assert "README.md" in paths

    def test_excludes_certificate_and_key_files(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("certs/server.pem", 200),
                    _blob("private.key", 150),
                    _blob("docs/overview.md", 400),
                ]
            )
            paths = provider.list_paths()
            assert "certs/server.pem" not in paths
            assert "private.key" not in paths
            assert "docs/overview.md" in paths

    def test_excludes_node_modules_directory(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("node_modules/lodash/index.js", 5000),
                    _blob("src/index.ts", 200),
                ]
            )
            paths = provider.list_paths()
            assert all("node_modules" not in p for p in paths)
            assert "src/index.ts" in paths

    def test_excludes_venv_directory(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("venv/lib/site-packages/foo.py", 1000),
                    _blob(".venv/pyvenv.cfg", 300),
                    _blob("README.md", 500),
                ]
            )
            paths = provider.list_paths()
            assert all("venv" not in p for p in paths)

    def test_skips_blobs_exceeding_1_mib(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("large_binary.bin", 2_000_000),
                    _blob("README.md", 500),
                ]
            )
            paths = provider.list_paths()
            assert "large_binary.bin" not in paths
            assert "README.md" in paths

    def test_large_office_files_are_listed_and_unreadable_ones_named(
        self, provider: GitHubContentProvider
    ) -> None:
        with respx.mock:
            self._setup(
                [
                    _blob("report.docx", 9_000_000) | {"sha": "s1"},
                    _blob("huge.pdf", 30_000_000),
                    _blob("old.doc", 10),
                    _blob("photo.png", 30_000_000),
                ]
            )
            assert provider.list_paths() == ["report.docx"]
            assert provider.file_version("report.docx") == "s1"
            assert provider.file_version("gone.md") is None
            assert provider.skipped_files() == {
                "huge.pdf": "too large",
                "old.doc": "old format, save it as .docx",
            }

    def test_file_over_1_mib_is_read_through_its_blob(
        self, provider: GitHubContentProvider
    ) -> None:
        with respx.mock:
            self._setup([_blob("big.pdf", 2_000_000) | {"sha": "s1"}])
            blob = respx.get(f"{BASE}/repos/{REPO}/git/blobs/s1").respond(
                json={"encoding": "base64", "size": 2_000_000, "content": _b64("no pdf")}
            )
            provider.list_paths()
            assert provider.read_file("big.pdf") is None  # damaged, but it was downloaded
            assert blob.called


# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------


class TestReadFile:
    def _setup_commits(self):
        respx.get(COMMITS_URL).mock(return_value=_commits_mock())

    def test_returns_decoded_utf8_content(self, provider: GitHubContentProvider) -> None:
        content = "# Hello World\n\nThis is a test document.\n"
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("README.md")).mock(return_value=_file_response(content))
            assert provider.read_file("README.md") == content

    def test_returns_none_for_404(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("missing.md")).mock(return_value=httpx.Response(404))
            assert provider.read_file("missing.md") is None

    def test_403_raises_instead_of_looking_deleted(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("restricted.md")).mock(
                return_value=httpx.Response(403, text="Forbidden")
            )
            with pytest.raises(IntegrationError, match="forbidden"):
                provider.read_file("restricted.md")

    def test_security_gate_blocks_env_on_direct_call(self, provider: GitHubContentProvider) -> None:
        # Must reject even if the caller bypasses list_paths().
        with respx.mock:
            self._setup_commits()
            assert provider.read_file(".env") is None
            assert provider.read_file(".env.production") is None

    def test_security_gate_blocks_pem_on_direct_call(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup_commits()
            assert provider.read_file("server.pem") is None
            assert provider.read_file("private.key") is None

    def test_returns_none_for_directory_listing(self, provider: GitHubContentProvider) -> None:
        # GitHub returns a list when the path resolves to a directory.
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("docs")).mock(
                return_value=httpx.Response(200, json=[{"name": "guide.md"}])
            )
            assert provider.read_file("docs") is None

    def test_returns_none_for_non_base64_encoding(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("symlink")).mock(
                return_value=httpx.Response(200, json={"encoding": "utf-8", "content": "target"})
            )
            assert provider.read_file("symlink") is None

    def test_returns_none_for_binary_content(self, provider: GitHubContentProvider) -> None:
        binary = b"\x00\x01\x02\x80\xff\xfe"
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("image.png")).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "encoding": "base64",
                        "size": len(binary),
                        "content": base64.b64encode(binary).decode(),
                    },
                )
            )
            assert provider.read_file("image.png") is None

    def test_returns_none_when_file_exceeds_1_mib(self, provider: GitHubContentProvider) -> None:
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("huge.md")).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "encoding": "base64",
                        "size": 2_000_000,
                        "content": _b64("x" * 100),
                    },
                )
            )
            assert provider.read_file("huge.md") is None

    def test_download_limit_stops_reading(
        self, provider: GitHubContentProvider, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("src.integrations.github.client._DOWNLOAD_LIMIT", 1_000)
        chunk_a = "a" * 100
        chunk_b = "b" * 100
        with respx.mock:
            self._setup_commits()
            respx.get(_contents_url("a.md")).mock(
                return_value=httpx.Response(
                    200,
                    json={"encoding": "base64", "size": 700, "content": _b64(chunk_a)},
                )
            )
            respx.get(_contents_url("b.md")).mock(
                return_value=httpx.Response(
                    200,
                    json={"encoding": "base64", "size": 400, "content": _b64(chunk_b)},
                )
            )
            # 700 bytes fits within 1000-byte cap; 700 + 400 = 1100 > 1000 so b.md is blocked.
            assert provider.read_file("a.md") == chunk_a
            assert provider.read_file("b.md") is None


# ---------------------------------------------------------------------------
# Retry behaviour
# ---------------------------------------------------------------------------


class TestRetry:
    def test_retries_on_500_then_succeeds(self, provider: GitHubContentProvider) -> None:
        content = "# Retried\n"
        with respx.mock:
            respx.get(COMMITS_URL).mock(return_value=_commits_mock())
            respx.get(_contents_url("README.md")).mock(
                side_effect=[
                    httpx.Response(500, text="Internal Server Error"),
                    _file_response(content),
                ]
            )
            assert provider.read_file("README.md") == content

    def test_raises_integration_error_after_all_retries_exhausted(
        self, provider: GitHubContentProvider
    ) -> None:
        with respx.mock:
            respx.get(COMMITS_URL).mock(return_value=httpx.Response(500, text="error"))
            with pytest.raises(IntegrationError):
                provider.current_revision()


def test_web_url_points_to_the_file_on_the_branch() -> None:
    provider = GitHubContentProvider(token=None, repo="acme/bot", branch="release/1")
    assert (
        provider.web_url("docs/My guide#1.md")
        == "https://github.com/acme/bot/blob/release/1/docs/My%20guide%231.md"
    )


def test_all_pages_of_repositories_are_listed() -> None:
    def page(request: httpx.Request) -> httpx.Response:
        count = 100 if request.url.params["page"] == "1" else 1
        names = [f"acme/r{request.url.params['page']}-{i:03}" for i in range(count)]
        items = [{"full_name": n, "default_branch": "main", "private": True} for n in names]
        return httpx.Response(200, json=items)

    with respx.mock:
        respx.get(f"{BASE}/user/repos").mock(side_effect=page)
        repos = list_repositories("t")
        assert len(repos) == 101
        assert repos[-1] == Repository(name="acme/r2-000", branch="main", private=True)
        respx.get(f"{BASE}/user/repos").respond(403)
        with pytest.raises(IntegrationError):
            list_repositories("t")
