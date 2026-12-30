#!/usr/bin/env python3
"""Ask the sample problems with the dummy tools and compare the answers with ours.

    python scripts/try_prompt_card.py                 # all sample problems, short
    python scripts/try_prompt_card.py card-1 big-1    # some of them
    python scripts/try_prompt_card.py "my own words"  # your own problem, with the full message

Needs DATABASE_URL, `onestop migrate` and the AI from .env, so every problem costs a little.
Everything is rolled back at the end, so the database stays as it was.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlalchemy as sa  # noqa: E402
from eval.seed_dummy import seed_dummy_tools  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncConnection  # noqa: E402

from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: E402
from src.modules.assistant.answer import build_provider  # noqa: E402
from src.modules.assistant.prompt_card import PromptCardPipeline  # noqa: E402
from src.modules.platform.db import get_engine  # noqa: E402
from src.modules.platform.settings import get_onestop_settings  # noqa: E402
from src.modules.platform.tables import t_tools  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "eval" / "sets" / "prompt_card.jsonl"


async def main(words: list[str]) -> None:
    samples = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines()]
    if words:
        chosen = [s for s in samples if s["id"] in words]
        samples = chosen or [{"id": "own", "problem": " ".join(words)}]

    settings = get_onestop_settings()
    embedder = get_embedder(settings.embedding_model)
    right = 0
    async with get_engine().connect() as conn:

        @asynccontextmanager
        async def connect() -> AsyncGenerator[AsyncConnection, None]:
            async with conn.begin_nested():
                yield conn

        outer = await conn.begin()
        try:
            # Tool names are unique, so tools that are already loaded are used where they are.
            loaded = await conn.scalar(
                sa.select(t_tools.c.space_id).where(t_tools.c.slug == "csv-cleaner")
            )
            space_id, _ = await seed_dummy_tools(conn, embedder, space_id=loaded)
            pipeline = PromptCardPipeline(
                connect=connect,
                embedder=embedder,
                make_provider=lambda: build_provider(settings),
                settings=settings,
            )
            for sample in samples:
                result = await pipeline.run(sample["problem"], space_id=space_id)
                expected = sample.get("outcome", result.outcome)
                right += expected == result.outcome
                print(f"\n[{sample['id']}] {sample['problem']}")
                print(f"  {result.outcome} ({result.tool_name or 'no tool'})")
                if expected != result.outcome:
                    print(f"  EXPECTED {expected}")
                for need in result.needs:
                    print(f"    {need.status:8} {need.text}  [{need.tool_name or '-'}]")
                if sample["id"] == "own":
                    print(f"\n{result.message}")
        finally:
            await outer.rollback()
    await get_engine().dispose()
    print(f"\n{right} of {len(samples)} as expected")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
