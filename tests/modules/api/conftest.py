"""Shared fixtures for the API integration tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection

from src.modules.api.app import create_app
from src.modules.api.deps import get_db_conn
from src.modules.platform.db import get_engine, reset_engine
from src.modules.platform.settings import reset_onestop_settings


@pytest.fixture
async def api_app(db_conn: AsyncConnection, test_db_url: str, monkeypatch: pytest.MonkeyPatch):
    """Create a test FastAPI app with the DB connection overridden.

    Requests share the test's own connection, so they see the rows a test
    inserted and everything is rolled back afterwards.  Each request runs in a
    savepoint, which is undone when the request raises, as in production.
    """
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-" + "x" * 32)
    # Chat opens its own connections, so the engine must point at the test database.
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    reset_onestop_settings()
    reset_engine()
    app = create_app()

    async def _override() -> AsyncGenerator[AsyncConnection, None]:
        async with db_conn.begin_nested():
            yield db_conn

    app.dependency_overrides[get_db_conn] = _override
    yield app
    await get_engine().dispose()
    reset_engine()
    reset_onestop_settings()


@pytest.fixture
async def client(api_app) -> AsyncGenerator[AsyncClient, None]:
    """Yield an HTTPX async test client for the API app."""
    async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://test") as c:
        yield c
