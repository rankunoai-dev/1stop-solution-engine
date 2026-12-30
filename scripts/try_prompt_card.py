#!/usr/bin/env python3
"""Try the prompt card pipeline with the dummy tools, without paying for an AI.

    python scripts/try_prompt_card.py                 # all sample problems, short
    python scripts/try_prompt_card.py partial-2       # one problem, with the full message
    python scripts/try_prompt_card.py "my own words"  # your own problem
    python scripts/try_prompt_card.py --real-ai "..."  # with the AI from .env (costs money)

Needs DATABASE_URL and `onestop migrate`.  Everything is rolled back at the end, so the
database stays as it was.  The fake AI does not think: it sends prepared answers, which
show the steps and the layout but not the quality of a card.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlalchemy as sa  # noqa: E402
from eval.seed_dummy import seed_dummy_tools  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncConnection  # noqa: E402

from src.integrations.embeddings.fastembed_local import get_embedder  # noqa: E402
from src.integrations.llm.base import Delta, Message, Usage  # noqa: E402
from src.modules.assistant.answer import build_provider  # noqa: E402
from src.modules.assistant.prompt_card import PromptCardPipeline  # noqa: E402
from src.modules.platform.db import get_engine  # noqa: E402
from src.modules.platform.settings import get_onestop_settings  # noqa: E402
from src.modules.platform.tables import t_tools  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "eval" / "sets" / "prompt_card.jsonl"


class PreparedAI:
    """Sends a fixed answer for each role; Slack counts as too big a change."""

    async def count_tokens(self, messages: list[Message]) -> int:
        return 0

    async def stream(self, messages: list[Message], **_: object) -> AsyncGenerator[Delta, None]:
        role, asked = messages[0].content.splitlines()[0], messages[-1].content
        # The first file named in the documents, so the code check accepts the card.
        file = next(iter(re.findall(r"`([\w/]+\.(?:py|js|md|yaml))`", asked)), "README.md")
        if "judge" in role:
            hard = "slack" in asked.split("</problem>")[0].lower()
            reply: dict[str, object] = {
                "bridgeable": not hard,
                "complexity": "too_complex" if hard else "code_small",
                "gap": "(prepared answer) One thing is missing.",
                "plain_explanation": "(prepared answer) One thing is missing.",
            }
        elif "card writer" in role:
            reply = {
                "context": "(prepared answer) What the tool does today.",
                "gap": "(prepared answer) What is missing.",
                "ask": f"(prepared answer) The one change to make in {file}.",
                "extra_guardrails": [],
                "files_to_read": [file],
                "verification": ["(prepared) New", "(prepared) Old", "(prepared) Help"],
            }
        elif "guide writer" in role:
            reply = {"steps": ["(prepared answer)"], "you_should_see": "(prepared answer)"}
        else:
            reply = {"ok": True, "problems": []}
        yield Delta(text=json.dumps(reply))

    async def get_usage(self) -> Usage:
        return Usage(input_tokens=0, output_tokens=0, cost_usd=Decimal("0"))


async def main(arguments: list[str]) -> None:
    real_ai = "--real-ai" in arguments
    words = [a for a in arguments if a != "--real-ai"]
    samples = [json.loads(line) for line in SAMPLES.read_text(encoding="utf-8").splitlines()]
    if words:
        chosen = [s for s in samples if s["id"] == words[0]]
        samples = chosen or [{"id": "own", "problem": " ".join(words)}]

    settings = get_onestop_settings()
    embedder = get_embedder(settings.embedding_model)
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
                make_provider=(lambda: build_provider(settings)) if real_ai else PreparedAI,
                settings=settings,
            )
            for sample in samples:
                result = await pipeline.run(sample["problem"], space_id=space_id)
                print(f"\n[{sample['id']}] {sample['problem']}")
                print(
                    f"  {result.score_percent}% {result.match_state} -> {result.outcome}"
                    f" ({result.tool_name or 'no tool'})"
                )
                if "state" in sample and sample["state"] != result.match_state:
                    print(f"  EXPECTED {sample['state']}")
                for requirement in result.requirements:
                    print(f"    {round(requirement.score * 100):3}%  {requirement.text}")
                if result.missing_words:
                    print(f"    not in the documents: {', '.join(result.missing_words)}")
                print(f"  steps: {' > '.join(result.steps)}")
                if words:
                    print(f"\n{result.message}")
        finally:
            await outer.rollback()
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
