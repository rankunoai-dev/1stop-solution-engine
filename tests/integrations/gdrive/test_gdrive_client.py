"""Tests for src.integrations.gdrive.client (R1.2)."""

from __future__ import annotations

import base64
import json
from unittest.mock import patch

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from src.core.errors import ConfigurationError, IntegrationError
from src.integrations.gdrive.client import (
    GOOGLE_SHEETS_MIME,
    XLSX_MIME,
    DriveFile,
    GoogleDriveClient,
)


def _make_sa_b64(*, mutate: dict[str, object] | None = None) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    payload: dict[str, object] = {
        "type": "service_account",
        "project_id": "test-proj",
        "private_key_id": "kid-1",
        "private_key": pem,
        "client_email": "reader@test-proj.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    if mutate:
        payload.update(mutate)
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


class TestServiceAccountParsing:
    def test_invalid_base64_raises_configuration_error(self) -> None:
        with pytest.raises(ConfigurationError, match="valid base64"):
            GoogleDriveClient("not-valid-base64!!!")

    def test_missing_client_email_raises_configuration_error(self) -> None:
        bad = base64.b64encode(json.dumps({"private_key": "abc"}).encode()).decode()
        with pytest.raises(ConfigurationError, match="client_email"):
            GoogleDriveClient(bad)


class TestGoogleDriveClient:
    @respx.mock
    def test_find_and_download_xlsx_and_caches_token(self) -> None:
        sa_b64 = _make_sa_b64()
        token_route = respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "tok-123", "expires_in": 3600},
            )
        )
        respx.get("https://www.googleapis.com/drive/v3/files").mock(
            return_value=httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "id": "file-1",
                            "name": "Registry.xlsx",
                            "mimeType": XLSX_MIME,
                            "modifiedTime": "2026-12-24T10:00:00Z",
                            "md5Checksum": "abc123",
                            "parents": ["folder-1"],
                        }
                    ]
                },
            )
        )
        respx.get("https://www.googleapis.com/drive/v3/files/file-1").mock(
            return_value=httpx.Response(200, content=b"PK\x03\x04xlsx-bytes")
        )

        with GoogleDriveClient(sa_b64) as client:
            found = client.find_file("folder-1", "Registry.xlsx")
            assert found is not None
            assert found.id == "file-1"
            content = client.download(found)
            assert content == b"PK\x03\x04xlsx-bytes"

        # Token endpoint called only once across find_file + download.
        assert token_route.call_count == 1

    @respx.mock
    def test_export_google_sheet_as_xlsx(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        export_route = respx.get("https://www.googleapis.com/drive/v3/files/sheet-9/export").mock(
            return_value=httpx.Response(200, content=b"exported-xlsx")
        )

        sheet = DriveFile(id="sheet-9", name="Master", mime_type=GOOGLE_SHEETS_MIME)
        with GoogleDriveClient(sa_b64) as client:
            data = client.download(sheet)

        assert data == b"exported-xlsx"
        assert export_route.calls[0].request.url.params["mimeType"] == XLSX_MIME

    @respx.mock
    def test_find_file_returns_none_when_empty(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        respx.get("https://www.googleapis.com/drive/v3/files").mock(
            return_value=httpx.Response(200, json={"files": []})
        )
        respx.get("https://www.googleapis.com/drive/v3/files/folder-1").mock(
            return_value=httpx.Response(200, json={"id": "folder-1"})
        )

        with GoogleDriveClient(sa_b64) as client:
            assert client.find_file("folder-1", "Missing.xlsx") is None

    @respx.mock
    def test_403_fails_fast_without_retry(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        route = respx.get("https://www.googleapis.com/drive/v3/files").mock(
            return_value=httpx.Response(403, text="forbidden")
        )

        with GoogleDriveClient(sa_b64) as client, pytest.raises(IntegrationError, match="403"):
            client.find_file("folder-1", "x")

        assert route.call_count == 1

    @respx.mock
    def test_retries_on_500_then_succeeds(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        route = respx.get("https://www.googleapis.com/drive/v3/files").mock(
            side_effect=[
                httpx.Response(503, text="unavailable"),
                httpx.Response(200, json={"files": [{"id": "f", "name": "n", "mimeType": "m"}]}),
            ]
        )

        with patch("time.sleep"), GoogleDriveClient(sa_b64) as client:
            assert client.find_file("folder-1", "it's.xlsx") is not None

        assert route.call_count == 2
        assert "name = 'it\\'s.xlsx'" in route.calls[1].request.url.params["q"]

    def test_invalid_pem_key_raises_configuration_error_on_token_exchange(self) -> None:
        bad_b64 = _make_sa_b64(mutate={"private_key": "not-a-pem-key"})
        with (
            GoogleDriveClient(bad_b64) as client,
            pytest.raises(ConfigurationError, match="PEM RSA"),
        ):
            client.find_file("folder-1", "x")

    @respx.mock
    def test_401_clears_cached_token_and_raises(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        respx.get("https://www.googleapis.com/drive/v3/files").mock(
            return_value=httpx.Response(401, text="unauthorized")
        )

        with GoogleDriveClient(sa_b64) as client:
            with pytest.raises(IntegrationError, match="401"):
                client.find_file("folder-1", "x")
            assert client._access_token is None

    @respx.mock
    def test_oauth_error_raises_integration_error(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(400, text="invalid_grant")
        )

        with (
            GoogleDriveClient(sa_b64) as client,
            pytest.raises(IntegrationError, match="OAuth token exchange"),
        ):
            client.find_file("folder-1", "x")

    @respx.mock
    def test_find_file_falls_back_when_only_file_is_shared(self) -> None:
        sa_b64 = _make_sa_b64()
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        )
        respx.get("https://www.googleapis.com/drive/v3/files").mock(
            side_effect=[
                httpx.Response(200, json={"files": []}),
                httpx.Response(
                    200,
                    json={
                        "files": [
                            {
                                "id": "sheet-1",
                                "name": "Tools_Registry",
                                "mimeType": GOOGLE_SHEETS_MIME,
                            }
                        ]
                    },
                ),
            ]
        )
        respx.get("https://www.googleapis.com/drive/v3/files/folder-1").mock(
            return_value=httpx.Response(404, text="not found")
        )

        with GoogleDriveClient(sa_b64) as client:
            found = client.find_file("folder-1", "Tools_Registry")
        assert found is not None
        assert found.id == "sheet-1"
