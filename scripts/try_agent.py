#!/usr/bin/env python3
"""Ask the chat agent the sample questions with the dummy tools and show every action.

    python scripts/try_agent.py                 # all samples
    python scripts/try_agent.py chain-1 no-1    # some of them
    python scripts/try_agent.py "my own words"  # your own question

Needs DATABASE_URL, `onestop migrate` and the AI from .env, so every question costs a little.
Everything is rolled back at the end, so the database stays as it was.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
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
from src.modules.assistant.agent_chat import agent_stream  # noqa: E402
from src.modules.platform.db import get_engine  # noqa: E402
from src.modules.platform.settings import get_onestop_settings  # noqa: E402
from src.modules.platform.tables import t_spaces, t_users  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "eval" / "sets" / "agent_plans.jsonl"


def result_of(events: list[dict]) -> list[str]:
    """Return the shape of the result, such as ["tool", "prompt"] or ["answer"]."""
    plan = next((e["plan"] for e in events if e["type"] == "plan"), None)
    if plan is None:
        return ["error"] if events[-1]["type"] == "error" else ["answer"]
    return [s["kind"] for s in plan["steps"]] + (["open"] if plan["open"] else [])


async def main(words: list[str]) -> None:
    samples = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines()]
    if words:
        chosen = [s for s in samples if s["id"] in words]
        samples = chosen or [{"id": "own", "problem": " ".join(words)}]

    embedder = get_embedder(get_onestop_settings().embedding_model)
    right = 0
    async with get_engine().connect() as conn:

        @asynccontextmanager
        async def connect() -> AsyncGenerator[AsyncConnection, None]:
            async with conn.begin_nested():
                yield conn

        outer = await conn.begin()
        try:
            space = await conn.scalar(sa.select(t_spaces.c.id).where(t_spaces.c.slug == "internal"))
            if space is None:
                space = uuid.uuid4()
                await conn.execute(
                    sa.insert(t_spaces).values(id=space, slug="internal", name="Internal")
                )
            await seed_dummy_tools(conn, embedder, space_id=space)
            user = uuid.uuid4()
            await conn.execute(
                sa.insert(t_users).values(id=user, email=f"{user.hex[:8]}@example.test")
            )
            for sample in samples:
                print(f"\n[{sample['id']}] {sample['problem']}")
                events = []
                async for raw in agent_stream(
                    sample["problem"], None, None, user, connect=connect, embedder=embedder
                ):
                    event = json.loads(raw.removeprefix("data: "))
                    events.append(event)
                    if event["type"] == "step":
                        print(f"  {event['kind']}: {event['text']}")
                    elif event["type"] in ("token", "error"):
                        print(event.get("text") or event["detail"])
                got = result_of(events)
                expected = sample.get("expect", [got])
                right += got in expected
                print(f"  => {got}" + ("" if got in expected else f"  EXPECTED {expected}"))
        finally:
            await outer.rollback()
    await get_engine().dispose()
    print(f"\n{right} of {len(samples)} as expected")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
