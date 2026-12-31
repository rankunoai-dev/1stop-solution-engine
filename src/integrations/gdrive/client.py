"""Google Drive API v3 client using service-account JWT auth (R1.2).

Authenticates via OAuth 2.0 ``jwt-bearer`` assertions signed with the
service account's RSA private key (``GDRIVE_SERVICE_ACCOUNT_JSON_B64``).
Finds or lists files in a shared folder and downloads them; a Google Sheet is
exported as an Excel file.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from typing import Any, Final

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import Field

from src.core.errors import ConfigurationError, IntegrationError, RateLimitExceededError
from src.core.rate_limiter import RateLimiterRegistry
from src.core.retry import with_retries
from src.core.schemas import StrictModel

__all__ = [
    "GOOGLE_SHEETS_MIME",
    "RATE_LIMIT_KEY",
    "XLSX_MIME",
    "DriveFile",
    "GoogleDriveClient",
]

_logger = logging.getLogger(__name__)

RATE_LIMIT_KEY: Final = "gdrive.api"
_DRIVE_SCOPE: Final = "https://www.googleapis.com/auth/drive.readonly"
_DRIVE_BASE_URL: Final = "https://www.googleapis.com/drive/v3"
_DEFAULT_TOKEN_URI: Final = "https://oauth2.googleapis.com/token"  # noqa: S105
_RPM_LIMIT: Final = 60
_FILE_FIELDS: Final = "id,name,mimeType,modifiedTime,md5Checksum,size,parents"

GOOGLE_SHEETS_MIME: Final = "application/vnd.google-apps.spreadsheet"
XLSX_MIME: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_REGISTRY = RateLimiterRegistry()


class DriveFile(StrictModel):
    """Metadata for a file returned by the Google Drive API."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mime_type: str = Field(min_length=1)
    modified_time: str | None = None
    md5_checksum: str | None = None
    size: int | None = None
    parents: list[str] = Field(default_factory=list)

    @property
    def parent_id(self) -> str | None:
        """Id of the folder that holds the file, if the app can see it."""
        return self.parents[0] if self.parents else None


def _b64url(data: bytes) -> str:
    """Return unpadded URL-safe base64 encoding for JWT segments."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _parse_service_account_b64(encoded: str) -> dict[str, str]:
    """Decode and validate a base64-encoded Google service-account JSON."""
    try:
        raw = base64.b64decode(encoded.strip(), validate=True)
        parsed = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = "GDRIVE_SERVICE_ACCOUNT_JSON_B64 is not valid base64 JSON"
        raise ConfigurationError(msg) from exc

    if not isinstance(parsed, dict):
        msg = "GDRIVE_SERVICE_ACCOUNT_JSON_B64 must decode to a JSON object"
        raise ConfigurationError(msg)

    for required in ("client_email", "private_key"):
        val = parsed.get(required)
        if not isinstance(val, str) or not val.strip():
            msg = f"Service account JSON missing required field '{required}'"
            raise ConfigurationError(msg)

    return {
        "client_email": parsed["client_email"],
        "private_key": parsed["private_key"],
        "private_key_id": str(parsed.get("private_key_id") or ""),
        "token_uri": str(parsed.get("token_uri") or _DEFAULT_TOKEN_URI),
    }


def _escape_query(value: str) -> str:
    """Escape *value* for use inside quotes in a Drive search."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _file_from_api(item: dict[str, Any]) -> DriveFile:
    """Map a Drive API file resource dictionary into :class:`DriveFile`."""
    return DriveFile(
        id=str(item["id"]),
        name=str(item.get("name") or "Untitled"),
        mime_type=str(item.get("mimeType") or ""),
        modified_time=item.get("modifiedTime"),
        md5_checksum=item.get("md5Checksum"),
        size=int(item["size"]) if item.get("size") else None,
        parents=[str(p) for p in (item.get("parents") or [])],
    )


class _NonRetryableDriveError(Exception):
    """Sentinel wrapper for 4xx client errors that must not be retried."""

    def __init__(self, error: IntegrationError) -> None:
        self.error = error
        super().__init__(str(error))


class GoogleDriveClient:
    """Read-only Google Drive API v3 client backed by a service account."""

    def __init__(
        self,
        service_account_json_b64: str,
        *,
        client: httpx.Client | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        """Initialise the client from a base64-encoded service-account JSON."""
        creds = _parse_service_account_b64(service_account_json_b64)
        self._client_email = creds["client_email"]
        self._private_key_pem = creds["private_key"]
        self._private_key_id = creds["private_key_id"]
        self._token_uri = creds["token_uri"]
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_s)
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> GoogleDriveClient:
        """Enter context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Exit context manager and release HTTP connections."""
        self.close()

    def _build_jwt_assertion(self) -> str:
        """Sign a short-lived RS256 OAuth2 JWT assertion."""
        now = int(time.time())
        header_obj: dict[str, str] = {"alg": "RS256", "typ": "JWT"}
        if self._private_key_id:
            header_obj["kid"] = self._private_key_id
        header = _b64url(json.dumps(header_obj, separators=(",", ":")).encode("utf-8"))
        claim = _b64url(
            json.dumps(
                {
                    "iss": self._client_email,
                    "scope": _DRIVE_SCOPE,
                    "aud": self._token_uri,
                    "iat": now,
                    "exp": now + 3600,
                },
                separators=(",", ":"),
            ).encode("utf-8")
        )
        signing_input = f"{header}.{claim}".encode("ascii")
        try:
            loaded = serialization.load_pem_private_key(
                self._private_key_pem.encode("utf-8"),
                password=None,
            )
        except Exception as exc:
            msg = "Service account private_key is not a valid PEM RSA key"
            raise ConfigurationError(msg) from exc

        if not isinstance(loaded, rsa.RSAPrivateKey):
            msg = "Service account private_key must be an RSA key"
            raise ConfigurationError(msg)

        signature = loaded.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{header}.{claim}.{_b64url(signature)}"

    def _ensure_access_token(self) -> str:
        """Return a cached OAuth access token or exchange a fresh JWT assertion."""
        if self._access_token is not None and time.monotonic() < self._token_expires_at:
            return self._access_token

        assertion = self._build_jwt_assertion()
        try:
            resp = self._client.post(
                self._token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
        except httpx.HTTPError as exc:
            raise IntegrationError("gdrive", f"OAuth token request failed: {exc}") from exc

        if resp.status_code != 200:
            raise IntegrationError(
                "gdrive",
                f"OAuth token exchange returned HTTP {resp.status_code}: {resp.text[:200]}",
            )

        payload = resp.json()
        token = str(payload.get("access_token") or "")
        if not token:
            raise IntegrationError("gdrive", "OAuth token response missing access_token")
        expires_in = int(payload.get("expires_in") or 3600)
        self._access_token = token
        self._token_expires_at = time.monotonic() + max(0, expires_in - 60)
        return token

    def _request(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Execute a rate-limited, retried GET request against the Drive API."""
        limiter = _REGISTRY.get_or_create(RATE_LIMIT_KEY, _RPM_LIMIT)

        def _attempt() -> httpx.Response:
            limiter.acquire(timeout_s=30.0)
            token = self._ensure_access_token()
            try:
                resp = self._client.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                raise IntegrationError("gdrive", f"Drive request failed: {exc}") from exc

            if resp.status_code == 429 or resp.status_code >= 500:
                raise IntegrationError(
                    "gdrive",
                    f"Transient Drive API HTTP {resp.status_code}",
                )
            if resp.status_code >= 400:
                if resp.status_code == 401:
                    self._access_token = None
                err = IntegrationError(
                    "gdrive",
                    f"Drive API HTTP {resp.status_code}: {resp.text[:200]}",
                )
                raise _NonRetryableDriveError(err)
            return resp

        try:
            return with_retries(_attempt)
        except RateLimitExceededError as exc:
            raise IntegrationError("gdrive", str(exc)) from exc
        except _NonRetryableDriveError as exc:
            raise exc.error from exc

    def _query_files(self, query: str) -> list[dict[str, Any]]:
        """Execute a Drive v3 ``files.list`` query and return raw file dicts."""
        resp = self._request(
            f"{_DRIVE_BASE_URL}/files",
            params={
                "q": query,
                "fields": "files(id,name,mimeType,modifiedTime,md5Checksum,parents)",
                "pageSize": 10,
                "includeItemsFromAllDrives": "true",
                "supportsAllDrives": "true",
            },
        )
        raw_files: list[dict[str, Any]] = resp.json().get("files") or []
        return raw_files

    def _is_folder_accessible(self, folder_id: str) -> bool:
        """Return True if *folder_id* is visible to the service account."""
        try:
            self._request(
                f"{_DRIVE_BASE_URL}/files/{folder_id}",
                params={"fields": "id", "supportsAllDrives": "true"},
            )
            return True
        except IntegrationError as exc:
            if "HTTP 404" in str(exc):
                return False
            raise

    def find_file(self, folder_id: str, file_name: str) -> DriveFile | None:
        """Locate *file_name* inside *folder_id*, falling back if only the file is shared."""
        escaped_name = _escape_query(file_name)
        escaped_folder = _escape_query(folder_id)
        files = self._query_files(
            f"'{escaped_folder}' in parents and name = '{escaped_name}' and trashed = false"
        )
        if not files and not self._is_folder_accessible(folder_id):
            _logger.warning(
                "Drive folder %s is not shared with service account; "
                "falling back to direct shared-file match for %s",
                folder_id,
                file_name,
            )
            files = self._query_files(f"name = '{escaped_name}' and trashed = false")
        if not files:
            return None
        return _file_from_api(files[0])

    def get_file(self, file_id: str) -> DriveFile:
        """Return the details of one file."""
        resp = self._request(
            f"{_DRIVE_BASE_URL}/files/{file_id}",
            params={"fields": _FILE_FIELDS, "supportsAllDrives": "true"},
        )
        return _file_from_api(resp.json())

    def list_all(self) -> list[DriveFile]:
        """Return every file and folder that is shared with the service account."""
        return self._list("trashed = false")

    def list_folder(self, folder_id: str) -> list[DriveFile]:
        """Return every file directly inside *folder_id*.

        Raises:
            IntegrationError: if the folder is not shared with the service account.
                An empty answer would make a sync delete all its documents.
        """
        files = self._list(f"'{_escape_query(folder_id)}' in parents and trashed = false")
        if not files and not self._is_folder_accessible(folder_id):
            raise IntegrationError(
                "gdrive", f"Folder {folder_id} was not found, or is not shared with this app"
            )
        return files

    def _list(self, query: str) -> list[DriveFile]:
        """Return all files that match *query*, from every page of the answer."""
        files: list[DriveFile] = []
        page_token: str | None = None
        while True:
            params = {
                "q": query,
                "fields": f"nextPageToken,files({_FILE_FIELDS})",
                "pageSize": 1000,
                "includeItemsFromAllDrives": "true",
                "supportsAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            data = self._request(f"{_DRIVE_BASE_URL}/files", params=params).json()
            files += [_file_from_api(item) for item in data.get("files") or []]
            page_token = data.get("nextPageToken")
            if not page_token:
                return files

    def export(self, drive_file: DriveFile, mime_type: str) -> bytes:
        """Return a Google Doc or Sheet converted to *mime_type*."""
        return self._request(
            f"{_DRIVE_BASE_URL}/files/{drive_file.id}/export", params={"mimeType": mime_type}
        ).content

    def download(self, drive_file: DriveFile) -> bytes:
        """Download raw file bytes or export a Google Sheet as ``.xlsx``."""
        if drive_file.mime_type == GOOGLE_SHEETS_MIME:
            return self.export(drive_file, XLSX_MIME)
        resp = self._request(
            f"{_DRIVE_BASE_URL}/files/{drive_file.id}",
            params={"alt": "media", "supportsAllDrives": "true"},
        )
        return resp.content
