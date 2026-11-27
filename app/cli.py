from __future__ import annotations

import argparse
import asyncio
import json

from app.core.logging import configure_logging
from app.db.session import SessionLocal, dispose_db, init_db
from app.seed import seed_all
from app.services.cache import cache
from app.services.tools.registry import tool_registry


async def _seed(with_samples: bool) -> None:
    configure_logging()
    await cache.connect()
    await init_db()
    async with SessionLocal() as db:
        await tool_registry.seed_builtins(db)
    result = await seed_all(with_samples=with_samples)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    await cache.close()
    await dispose_db()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Agent Foundry CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)
    seed = subparsers.add_parser("seed", help="initialize schema and load demo data")
    seed.add_argument("--no-samples", action="store_true", help="skip demo runs and eval runs")
    args = parser.parse_args()

    if args.command == "seed":
        asyncio.run(_seed(with_samples=not args.no_samples))


if __name__ == "__main__":
    main()
