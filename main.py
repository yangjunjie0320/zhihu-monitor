"""zhihu-monitor entrypoint: long-running service or single round (--once)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import timedelta

import httpx

from src import log
from src.config import Settings, load_settings
from src.cookies import load_cookie_header
from src.pipeline import Pipeline
from src.timeutil import now_beijing

logger = logging.getLogger(__name__)


async def _run(settings: Settings, *, once: bool, dry_run: bool) -> None:
    async with httpx.AsyncClient() as http:
        pipeline = Pipeline(settings, http, dry_run=dry_run)
        # NOTE: "zhihu-monitor started" / "next fire" wording is a contract
        # with maintain/verify.sh grep assertions; change both together.
        logger.info(
            "zhihu-monitor started: users=%d webhooks=%d interval=%dmin dry_run=%s",
            len({t.user_id for t in settings.targets}),
            len(settings.unique_webhooks),
            settings.interval_minutes,
            dry_run,
        )
        if once:
            await pipeline.run_once()
            logger.info("single round finished")
            return

        interval = settings.interval_minutes * 60
        while True:
            try:
                await pipeline.run_once()
            except Exception:
                # A failed round must not kill the service; next round retries
                logger.exception("monitoring round failed")
            next_at = now_beijing() + timedelta(seconds=interval)
            logger.info("next fire at %s (in %ds)", next_at.strftime("%Y-%m-%d %H:%M:%S"), interval)
            await asyncio.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor Zhihu users, push Feishu cards")
    parser.add_argument("--config", default="config.yaml", help="path to config.yaml")
    parser.add_argument("--once", action="store_true", help="run one round and exit")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="fetch and build cards but write/send nothing",
    )
    args = parser.parse_args()

    try:
        settings = load_settings(args.config)
    except RuntimeError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1

    log.setup(settings.log_dir)

    # Startup validation: a missing/broken cookie file is fatal (DESIGN.md)
    try:
        load_cookie_header(settings.cookie_file)
    except RuntimeError:
        logger.critical("cookie validation failed", exc_info=True)
        return 1

    try:
        asyncio.run(_run(settings, once=args.once, dry_run=args.dry_run))
    except KeyboardInterrupt:
        logger.info("zhihu-monitor stopped by user")
    return 0


if __name__ == "__main__":
    sys.exit(main())
