"""GitHub REST API content provider (R1.3).

Implements the ContentProvider protocol (src.modules.ingestion.pipeline) over
the GitHub REST API v2022-11-28.  Authentication is via a Personal Access Token
or GitHub App installation token passed at construction time.

Resource limits (ARCHITECTURE §6.2):
  * 1 MiB per file — larger blobs are skipped silently.
  * 20 MiB total repo payload across all read_file() calls combined.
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
from typing import Final
from urllib.parse import quote

import httpx

from src.core.errors import IntegrationError, RateLimitExceededError
from src.core.rate_limiter import RateLimiterRegistry
from src.core.retry import with_retries

__all__ = ["RATE_LIMIT_KEY", "GitHubContentProvider"]

_logger = logging.getLogger(__name__)

RATE_LIMIT_KEY: Final = "github.api"

_FILE_SIZE_LIMIT: Final = 1_048_576  # 1 MiB per blob
_REPO_SIZE_LIMIT: Final = 20_971_520  # 20 MiB cumulative across all blobs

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
        # Populated by _load_tree(); {path: byte_size} for O(1) lookup in read_file.
        self._tree_by_path: dict[str, int] | None = None
        # Ordered list preserved for the sequential 20-MiB cap in list_paths().
        self._tree_items: list[tuple[str, int]] | None = None
        # Running total of bytes fetched; enforces the 20-MiB repo-level cap.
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
        """Return all indexable paths within size limits for the current revision.

        Files are returned in tree order.  Once the cumulative size of selected
        files would exceed 20 MiB, the remaining files are logged and omitted.
        The caller (sync_source) applies a further ``1stop.yaml`` filter on top.
        """
        items = self._load_tree()
        result: list[str] = []
        total = 0
        for path, size in items:
            if total + size > _REPO_SIZE_LIMIT:
                _logger.warning(
                    "github: 20 MiB repo cap reached after %d files; omitting %d more",
                    len(result),
                    len(items) - len(result),
                )
                break
            result.append(path)
            total += size
        return result

    def read_file(self, path: str) -> str | None:
        """Fetch and decode *path* at the current revision, or return ``None``.

        Returns ``None`` for missing files, binary files, files exceeding the
        1-MiB per-file limit, and any path blocked by the security exclusion
        rules — even if the caller bypasses list_paths().
        """
        # Security gate: enforced here, not only at tree-load time.
        if _should_exclude(path):
            _logger.warning("github: read_file(%s) blocked by exclusion rules", path)
            return None

        sha = self.current_revision()

        # Fast-path skip if the tree is loaded and path is definitely absent.
        # "1stop.yaml" is exempted: it may not be in the filtered tree but the
        # pipeline always requests it explicitly.
        if (
            self._tree_by_path is not None
            and path not in self._tree_by_path
            and not path.endswith("1stop.yaml")
        ):
            return None

        r = self._request(f"/repos/{self._repo}/contents/{path}", ref=sha)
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
        if size > _FILE_SIZE_LIMIT:
            _logger.warning("github: skipping %s (%d bytes > 1 MiB limit)", path, size)
            return None
        raw = base64.b64decode(data.get("content", "").replace("\n", ""))
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None

        with self._size_lock:
            if self._bytes_fetched + size > _REPO_SIZE_LIMIT:
                _logger.warning(
                    "github: 20 MiB repo cap reached; skipping %s (%d bytes)", path, size
                )
                return None
            self._bytes_fetched += size
        return text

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

    def _load_tree(self) -> list[tuple[str, int]]:
        """Fetch and cache the full recursive git tree for the current revision.

        Returns a list of ``(path, byte_size)`` tuples for blobs that pass the
        security exclusion rules and are within the 1-MiB per-file limit.
        The list order mirrors the GitHub API response order.
        """
        if self._tree_items is not None:
            return self._tree_items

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

        items: list[tuple[str, int]] = []
        index: dict[str, int] = {}
        for item in data.get("tree", []):
            if item.get("type") != "blob":
                continue
            path: str = item["path"]
            size: int = item.get("size", 0)
            if _should_exclude(path):
                continue
            if size > _FILE_SIZE_LIMIT:
                _logger.debug(
                    "github: blob exceeds 1 MiB limit; skipping %s (%d bytes)", path, size
                )
                continue
            items.append((path, size))
            index[path] = size

        self._tree_items = items
        self._tree_by_path = index
        return items
