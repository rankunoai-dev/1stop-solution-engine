#!/usr/bin/env python3
"""Load the dummy tools into the app's database, to show the prompt card screen.

    python scripts/load_dummy_tools.py

Needs DATABASE_URL and `onestop migrate`.  Use a database made for a demo: the dummy
tools show up next to the real ones.  Running it again changes nothing.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlalchemy as sa  # noqa: E402
from eval.seed_dummy import seed_dummy_tools  # noqa: E402

from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: E402
from src.modules.platform.db import get_engine  # noqa: E402
from src.modules.platform.settings import get_onestop_settings  # noqa: E402
from src.modules.platform.tables import t_spaces  # noqa: E402


async def main() -> None:
    embedder = get_embedder(get_onestop_settings().embedding_model)
    async with get_engine().begin() as conn:
        space_id = await conn.scalar(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
        if space_id is None:
            space_id = uuid.uuid4()
            await conn.execute(
                sa.insert(t_spaces).values(id=space_id, slug="internal", name="Internal")
            )
        _, tools = await seed_dummy_tools(conn, embedder, space_id=space_id)
    await get_engine().dispose()
    print(f"Dummy tools in the database: {', '.join(tools)}")


if __name__ == "__main__":
    asyncio.run(main())
