"""GitHub REST API content provider (R1.3).

Implements the ContentProvider protocol (src.modules.ingestion.pipeline) over
the GitHub REST API v2022-11-28.  Authentication is via a Personal Access Token
or GitHub App installation token passed at construction time.

Resource limits (ARCHITECTURE §6.2):
  * 1 MiB per text file, 15 MiB per Word, PowerPoint, PDF or Excel file.
  * 100 MiB of downloads in one sync; unchanged files are not downloaded.
  * Rate: 80 req/min client-side (GitHub allows 5 000/hour for authenticated
    tokens; 80 RPM is deliberately conservative to leave headroom for bursts
    and avoid triggering the secondary abuse limit).

Security constraints enforced at every call boundary, regardless of how the
provider is invoked:
  * .env*, *.pem, *.key, *credentials*.json, *service-account*.json are never
    returned, even if the caller bypasses list_paths() and calls read_file()
    directly.
  * node_modules/, venv/, .venv/, .git/, vendor/ are excluded at tree-load time
    so they never appear in list_paths().
"""

from __future__ import annotations

import base64
import logging
import threading
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote

import httpx

from src.core.errors import IntegrationError, RateLimitExceededError
from src.core.rate_limiter import RateLimiterRegistry
from src.core.retry import with_retries
from src.integrations.documents.convert import is_too_large, skip_reason, to_markdown

__all__ = ["RATE_LIMIT_KEY", "GitHubContentProvider", "Repository", "list_repositories"]

_logger = logging.getLogger(__name__)

RATE_LIMIT_KEY: Final = "github.api"

_CONTENTS_API_LIMIT: Final = 1_048_576  # GitHub sends no text above 1 MiB here
_PAGE_SIZE: Final = 100  # the most GitHub gives in one answer
_DOWNLOAD_LIMIT: Final = 104_857_600  # 100 MiB of documents in one sync

# Top-level directory names that are never traversed.
_EXCLUDED_DIRS: Final = frozenset(
    {"node_modules", "venv", ".venv", "__pycache__", ".git", "vendor"}
)

# Module-level registry shared across all GitHub provider instances.
_REGISTRY = RateLimiterRegistry()


def _should_exclude(path: str) -> bool:
    """Return True for any path that must never be ingested for security reasons.

    The check is intentionally applied at both tree-load time and read_file()
    time so that a caller who bypasses list_paths() still cannot exfiltrate
    secrets via a direct read_file(".env") call.
    """
    parts = path.split("/")
    # Block excluded directories anywhere in the hierarchy above the filename.
    for part in parts[:-1]:
        if part in _EXCLUDED_DIRS:
            return True
    name = parts[-1].lower()
    if name.startswith(".env"):
        return True
    if name.endswith((".pem", ".key", ".p12", ".pfx", ".crt", ".cer")):
        return True
    return ("credential" in name or "service-account" in name) and name.endswith(".json")


@dataclass(frozen=True)
class Repository:
    """A repository that the token can read."""

    name: str
    branch: str
    private: bool


class GitHubContentProvider:
    """ContentProvider backed by the GitHub REST API.

    Args:
        token:  Personal access token or GitHub App installation token.  Without
                one, only public repos can be read (60 requests an hour).
        repo:   Owner-and-repo slug, e.g. ``"acme/internal-docs"``.
        branch: Default branch to sync; defaults to ``"main"``.
    """

    def __init__(self, token: str | None, repo: str, branch: str = "main") -> None:
        """Initialise the provider; does not make any API calls until the first method call."""
        self._repo = repo
        self._branch = branch
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            base_url="https://api.github.com",
            headers=headers,
            timeout=httpx.Timeout(30.0, connect=10.0),
        )
        self._revision: str | None = None
        # Populated by _load_tree(): {path: (byte size, git hash)}.
        self._tree: dict[str, tuple[int, str | None]] | None = None
        self._skipped: dict[str, str] = {}
        # Running total of bytes fetched; enforces the download limit.
        self._bytes_fetched: int = 0
        # The sync reads several files at once from different threads.
        self._size_lock = threading.Lock()

    # ------------------------------------------------------------------
    # ContentProvider protocol
    # ------------------------------------------------------------------

    def web_url(self, path: str) -> str:
        """Return the address of *path* on github.com."""
        return f"https://github.com/{self._repo}/blob/{quote(self._branch)}/{quote(path)}"

    def current_revision(self) -> str:
        """Return the latest commit SHA for the configured branch."""
        if self._revision is not None:
            return self._revision
        r = self._request(f"/repos/{self._repo}/commits/{self._branch}")
        if r.status_code == 404:
            raise IntegrationError("github", f"not found: {self._repo}@{self._branch}")
        if r.status_code == 403:
            raise IntegrationError("github", f"forbidden: {r.text[:200]}")
        self._revision = r.json()["sha"]
        return self._revision

    def list_paths(self) -> list[str]:
        """Return all paths within the size limits, in tree order.

        The caller (sync_source) applies a further ``1stop.yaml`` filter on top.
        """
        return list(self._load_tree())

    def file_version(self, path: str) -> str | None:
        """Return the hash git keeps for *path*; it changes only with the content."""
        entry = self._load_tree().get(path)
        return entry[1] if entry else None

    def skipped_files(self) -> dict[str, str]:
        """Return the documents that cannot be read: ``{path: reason}``."""
        self._load_tree()
        return dict(self._skipped)

    def read_file(self, path: str) -> str | None:
        """Fetch *path* at the current revision as text, or return ``None``.

        Word, PowerPoint, PDF and Excel files are converted to Markdown.
        Returns ``None`` for missing files, files without readable text, files
        over the size limit, and any path blocked by the security exclusion
        rules, even if the caller bypasses list_paths().
        """
        # Security gate: enforced here, not only at tree-load time.
        if _should_exclude(path):
            _logger.warning("github: read_file(%s) blocked by exclusion rules", path)
            return None

        sha = self.current_revision()
        entry = self._tree.get(path) if self._tree is not None else None
        # "1stop.yaml" is exempted: the pipeline always requests it explicitly.
        if self._tree is not None and entry is None and not path.endswith("1stop.yaml"):
            return None

        if entry is not None and entry[0] > _CONTENTS_API_LIMIT:
            # The contents address leaves out the text of files over 1 MiB.
            r = self._request(f"/repos/{self._repo}/git/blobs/{entry[1]}")
        else:
            r = self._request(f"/repos/{self._repo}/contents/{quote(path)}", ref=sha)
        if r.status_code == 404:
            return None
        if r.status_code == 403:
            # Not "missing": treating it as absent would delete the document.
            raise IntegrationError("github", f"forbidden reading {path}")

        data = r.json()
        if isinstance(data, list):
            # path resolved to a directory listing
            return None
        if data.get("encoding") != "base64":
            return None

        size: int = data.get("size", 0)
        if is_too_large(path, size):
            _logger.warning("github: skipping %s (%d bytes, over the limit)", path, size)
            return None
        with self._size_lock:
            if self._bytes_fetched + size > _DOWNLOAD_LIMIT:
                _logger.warning("github: download limit reached; skipping %s", path)
                return None
            self._bytes_fetched += size
        return to_markdown(path, base64.b64decode(data.get("content", "")))

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _request(self, path: str, **params: str) -> httpx.Response:
        """Make a single rate-limited, retried GET request.

        Only truly transient failures (network errors, 5xx, 429) are retried.
        403 and 404 are returned as-is so callers can handle them explicitly —
        retrying a 403 wastes quota and delays a real permission error.
        """

        def call() -> httpx.Response:
            _REGISTRY.get_or_create(RATE_LIMIT_KEY, 80).acquire(timeout_s=30.0)
            try:
                r = self._client.get(path, params=params or None)
            except httpx.RequestError as exc:
                raise IntegrationError("github", str(exc)) from exc
            if r.status_code == 401:
                raise PermissionError("GitHub rejected GITHUB_TOKEN: it is wrong or has expired")
            if r.status_code == 429:
                # Respect GitHub's Retry-After header when present.
                retry_after = float(r.headers.get("retry-after", "60"))
                raise RateLimitExceededError(RATE_LIMIT_KEY, retry_after)
            if r.status_code >= 500:
                raise IntegrationError("github", f"HTTP {r.status_code}: {r.text[:100]}")
            return r

        return with_retries(
            call,
            retry_on=(ConnectionError, TimeoutError, RateLimitExceededError, IntegrationError),
        )

    def _load_tree(self) -> dict[str, tuple[int, str | None]]:
        """Fetch and cache the file list: ``{path: (byte size, git hash)}``.

        Holds the files that pass the security exclusion rules and are within
        the size limit for their type.
        """
        if self._tree is not None:
            return self._tree

        sha = self.current_revision()
        r = self._request(f"/repos/{self._repo}/git/trees/{sha}", recursive="1")
        if r.status_code == 404:
            raise IntegrationError("github", f"tree not found for sha={sha[:8]}")
        if r.status_code == 403:
            raise IntegrationError("github", "forbidden reading tree")

        data = r.json()
        if data.get("truncated"):
            # Files missing from a partial list would look deleted.
            raise IntegrationError("github", f"file list for {self._repo} was cut off")

        tree: dict[str, tuple[int, str | None]] = {}
        for item in data.get("tree", []):
            path: str = item["path"]
            size: int = item.get("size", 0)
            if item.get("type") != "blob" or _should_exclude(path):
                continue
            if reason := skip_reason(path, size):
                self._skipped[path] = reason
            elif not is_too_large(path, size):
                tree[path] = (size, item.get("sha"))
        self._tree = tree
        return tree


def list_repositories(token: str) -> list[Repository]:
    """Return every repository that *token* can read, sorted by name."""
    client = GitHubContentProvider(token=token, repo="")
    repos: list[Repository] = []
    page = 1
    while True:
        r = client._request("/user/repos", per_page=str(_PAGE_SIZE), page=str(page))
        if r.status_code != 200:
            raise IntegrationError("github", f"HTTP {r.status_code} listing the repositories")
        items = r.json()
        repos += [
            Repository(name=i["full_name"], branch=i["default_branch"], private=i["private"])
            for i in items
        ]
        if len(items) < _PAGE_SIZE:
            return sorted(repos, key=lambda repo: repo.name.lower())
        page += 1
