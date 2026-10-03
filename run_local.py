"""Local dev runner — sets WindowsSelectorEventLoopPolicy before uvicorn starts.

psycopg async requires SelectorEventLoop; Python 3.8+ on Windows defaults to
ProactorEventLoop, which is incompatible.  This shim fixes that for local dev
only.  The Dockerfile/Railway entrypoint runs on Linux where this is a no-op.
"""

import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn  # noqa: E402 — must come after the policy is set

if __name__ == "__main__":
    uvicorn.run(
        "src.modules.api.app:app",
        host="0.0.0.0",  # noqa: S104 — local dev only
        port=8000,
        reload=True,
    )
