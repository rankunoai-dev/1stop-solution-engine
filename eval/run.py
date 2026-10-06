"""CLI entry point for the evaluation harness.

Usage::

    python -m eval.run --set catalog
    python -m eval.run --set in_tool --top-k 5 --threshold 0.6
    python -m eval.run --set both --config no-recency
    python -m eval.run --set catalog --db-url postgresql+psycopg_async://...

Exits with code 1 when any set's recall@K falls below --threshold.
Reads TEST_DATABASE_URL from the environment when --db-url is not given.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from sqlalchemy.ext.asyncio import create_async_engine

from eval.runner import CONFIGS, SETS_DIR, format_report, load_eval_set, run_eval_set, seed_corpus

_DEFAULT_DB = "postgresql+psycopg_async://onestop:onestop_dev@localhost:5432/onestop_test"


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="1Stop retrieval evaluation harness")
    p.add_argument(
        "--set",
        dest="eval_set",
        choices=["catalog", "in_tool", "both"],
        default="catalog",
        help="Eval set to run (default: catalog)",
    )
    p.add_argument(
        "--config",
        choices=list(CONFIGS),
        default="default",
        help="Named RankingWeights config (default: default)",
    )
    p.add_argument("--top-k", type=int, default=5, help="Top-K cutoff (default: 5)")
    p.add_argument(
        "--threshold",
        type=float,
        default=0.6,
        help="Minimum recall@K — exits 1 if below (default: 0.6)",
    )
    p.add_argument("--db-url", default=None, help="Override TEST_DATABASE_URL")
    return p.parse_args()


def main() -> None:
    """Run the retrieval evaluation harness and exit 0/1."""
    args = _parse_args()
    db_url = args.db_url or os.environ.get("TEST_DATABASE_URL", _DEFAULT_DB)
    if not db_url.startswith("postgresql+psycopg_async"):
        db_url = db_url.replace("postgresql+psycopg://", "postgresql+psycopg_async://")

    set_names: list[str] = ["catalog", "in_tool"] if args.eval_set == "both" else [args.eval_set]
    failed = asyncio.run(_run(db_url, set_names, args.config, args.top_k, args.threshold))
    sys.exit(1 if failed else 0)


async def _run(
    db_url: str,
    set_names: list[str],
    config: str,
    top_k: int,
    threshold: float,
) -> bool:
    engine = create_async_engine(db_url, echo=False)
    failed = False
    try:
        async with engine.begin() as conn:
            space_id, tool_map = await seed_corpus(conn)
            for name in set_names:
                path = SETS_DIR / f"{name}.jsonl"
                queries = load_eval_set(path)
                result = await run_eval_set(
                    conn,
                    queries,
                    space_id,
                    tool_map,
                    config_name=config,
                    set_name=name,
                    top_k=top_k,
                )
                print(format_report(result))  # noqa: T201
                if result.recall_at_k < threshold:
                    print(  # noqa: T201
                        f"  REGRESSION: recall@{top_k}={result.recall_at_k:.3f}"
                        f" < threshold={threshold}",
                        file=sys.stderr,
                    )
                    failed = True
    finally:
        await engine.dispose()
    return failed


if __name__ == "__main__":
    main()
