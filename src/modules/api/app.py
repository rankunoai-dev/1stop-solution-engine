"""FastAPI application factory for the 1Stop API (R0.9 → R0.11).

Usage::

    # In production (e.g. via uvicorn or the CLI):
    uvicorn src.modules.api.app:app
    onestop serve --port 8000

    # In tests:
    from src.modules.api.app import create_app
    app = create_app()

The ``lifespan`` context manager bootstraps the initial admin user on startup
when ``BOOTSTRAP_ADMIN_EMAIL`` is configured.

CORS
----
In development (and when ``APP_URL`` is not set), all origins are allowed.
In production, only ``APP_URL`` is in the allow-list.

Exception handling
------------------
Unhandled exceptions are caught, logged, and returned as a generic 500
response so stack traces never leak to clients.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

# psycopg async requires SelectorEventLoop; Windows defaults to ProactorEventLoop.
# Set this at import time so uvicorn reload subprocesses also get the right policy.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from src.core.config import Environment
from src.modules.api.routes_admin_audit import router_admin_audit
from src.modules.api.routes_admin_jobs import router_admin_jobs
from src.modules.api.routes_admin_quarantine import router_admin_quarantine
from src.modules.api.routes_admin_spend import router_admin_spend
from src.modules.api.routes_admin_sync import router_admin_sync
from src.modules.api.routes_admin_users import router_admin_users
from src.modules.api.routes_auth import router_auth
from src.modules.api.routes_catalog import router_catalog
from src.modules.api.routes_chat import router_chat, router_conversations
from src.modules.api.routes_tools import router_tools
from src.modules.platform.auth import bootstrap_admin
from src.modules.platform.db import transaction
from src.modules.platform.handlers import DEFAULT_WORKER_KINDS, register_all_handlers
from src.modules.platform.settings import get_onestop_settings
from src.modules.platform.worker import WorkerLoop

__all__ = ["app", "create_app"]

_logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Create and configure a FastAPI application instance.

    Returns:
        A fully configured ``FastAPI`` application with all routers,
        CORS middleware, health endpoint, and global exception handler.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        """Run startup/shutdown hooks and optional in-process background worker."""
        _ = app  # FastAPI passes the app; not used here
        register_all_handlers()
        s = get_onestop_settings()
        if s.bootstrap_admin_email:
            async with transaction() as conn:
                await bootstrap_admin(conn, s.bootstrap_admin_email)

        worker_loop: WorkerLoop | None = None
        worker_task: asyncio.Task[None] | None = None
        if os.environ.get("ONESTOP_RUN_WORKER", "1") == "1" and s.database_url:
            worker_loop = WorkerLoop(kinds=list(DEFAULT_WORKER_KINDS))
            worker_task = asyncio.create_task(worker_loop.run_until_stopped())
            _logger.info("Background worker started for kinds=%s", ",".join(DEFAULT_WORKER_KINDS))
        try:
            yield
        finally:
            if worker_loop is not None:
                worker_loop.stop()
            if worker_task is not None:
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task

    application = FastAPI(title="1Stop API", lifespan=lifespan)

    # -- Settings / production logging ----------------------------------------
    s = get_onestop_settings()
    if s.environment == Environment.PRODUCTION:
        logging.basicConfig(
            level=logging.INFO,
            format='{"level":"%(levelname)s","msg":"%(message)s","time":"%(asctime)s"}',
        )

    # -- CORS -----------------------------------------------------------------
    cors_origins: list[str] = (
        [s.app_url] if s.environment == Environment.PRODUCTION and s.app_url else ["*"]
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # -- Global exception handler ---------------------------------------------
    @application.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        _logger.exception(
            "Unhandled exception on %s %s",
            request.method,
            request.url.path,
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    # -- Health ---------------------------------------------------------------
    @application.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        """Return service health. No auth required."""
        return {"status": "ok"}

    # -- Routers --------------------------------------------------------------
    application.include_router(router_auth)
    application.include_router(router_admin_users)
    application.include_router(router_chat)
    application.include_router(router_conversations)
    application.include_router(router_admin_spend)
    application.include_router(router_admin_jobs)
    application.include_router(router_admin_sync)
    application.include_router(router_tools)
    application.include_router(router_catalog)
    application.include_router(router_admin_quarantine)
    application.include_router(router_admin_audit)

    # -- SPA (last; must come after all API routes to avoid intercepting them) -
    static_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "web", "dist")
    if os.path.isdir(static_dir):
        index_html = os.path.join(static_dir, "index.html")

        # Static assets must be mounted BEFORE the catch-all route so that
        # /assets/... requests get the correct MIME type, not index.html.
        application.mount(
            "/assets", StaticFiles(directory=os.path.join(static_dir, "assets")), name="assets"
        )

        @application.get("/{full_path:path}", include_in_schema=False)
        async def _spa_fallback(full_path: str) -> FileResponse:
            return FileResponse(index_html)

    return application


app = create_app()
