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

from fastapi import FastAPI, HTTPException, Request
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
from src.modules.api.routes_chat import finish_running_answers, router_chat, router_conversations
from src.modules.api.routes_prompt_card import router_prompt_card
from src.modules.api.routes_tools import router_tools
from src.modules.platform.auth import bootstrap_admin
from src.modules.platform.db import transaction
from src.modules.platform.handlers import build_worker_loops, register_all_handlers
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

        worker_loops: list[WorkerLoop] = []
        worker_tasks: list[asyncio.Task[None]] = []
        if os.environ.get("ONESTOP_RUN_WORKER", "1") == "1" and s.database_url:
            worker_loops = build_worker_loops()
            worker_tasks = [asyncio.create_task(w.run_until_stopped()) for w in worker_loops]
            _logger.info("Background worker started with %d loops", len(worker_loops))
        try:
            yield
        finally:
            await finish_running_answers()
            for worker_loop in worker_loops:
                worker_loop.stop()
            for worker_task in worker_tasks:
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
    if s.app_url:
        cors_origins: list[str] = [s.app_url]
    elif s.environment == Environment.PRODUCTION:
        cors_origins = []
    else:
        cors_origins = [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ]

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
    @application.get("/api/health", tags=["ops"])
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
    application.include_router(router_prompt_card)
    application.include_router(router_catalog)
    application.include_router(router_admin_quarantine)
    application.include_router(router_admin_audit)

    # -- SPA (last; must come after all API routes to avoid intercepting them) -
    static_dir = os.path.join(os.path.dirname(__file__), "..", "..", "..", "web", "dist")
    if os.path.isdir(static_dir):
        index_html = os.path.join(static_dir, "index.html")
        assets_dir = os.path.join(static_dir, "assets")

        # Static assets must be mounted BEFORE the catch-all route so that
        # /assets/... requests get the correct MIME type, not index.html.
        if os.path.isdir(assets_dir):
            application.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @application.get("/{full_path:path}", include_in_schema=False)
        async def _spa_fallback(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            # Never cached: after an update an old page would ask for files that are gone.
            return FileResponse(index_html, headers={"Cache-Control": "no-store"})

    return application


app = create_app()
