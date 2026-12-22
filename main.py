"""zhihu-monitor entrypoint: long-running service or single round (--once)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta

import httpx
import lark_oapi as lark

from src import log
from src.atomic_json import AtomicJsonError
from src.config import Settings, load_settings
from src.cookies import load_cookie_header
from src.health import HealthStore
from src.pipeline import Pipeline, RoundResult
from src.selfcheck import find_problems
from src.sender import Sender
from src.timeutil import BEIJING_TZ, now_beijing

logger = logging.getLogger(__name__)


def build_lark_client(settings: Settings) -> lark.Client:
    if not settings.app_id or not settings.app_secret:
        raise RuntimeError("app_id and app_secret must be configured (use --dry-run to skip)")
    return lark.Client.builder().app_id(settings.app_id).app_secret(settings.app_secret).build()


def parse_since(value: str) -> datetime:
    """Parse `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` as Beijing time."""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=BEIJING_TZ)
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD[ HH:MM], got {value!r}")


def write_health(health: HealthStore, result: RoundResult, next_at: datetime | None) -> None:
    """Record a finished round. A failed write must not stop monitoring."""
    error = {"message": result.last_error} if result.last_error else None
    try:
        health.write(
            status=result.status,
            cycle=result.cycle,
            next_cycle_at=next_at,
            last_error=error,
            mark_healthy=result.status == "healthy",
        )
    except AtomicJsonError:
        logger.exception("failed to write health.json")


async def _run(
    settings: Settings, *, once: bool, dry_run: bool, backfill_since: datetime | None = None
) -> int:
    async with httpx.AsyncClient() as http:
        sender = None
        if not dry_run:
            missing = [t.user_id for t in settings.targets if not t.chat_ids]
            if missing:
                raise RuntimeError(
                    f"targets missing chat_ids: {missing} (run --list-chats to pick)"
                )
            sender = Sender(build_lark_client(settings), settings.data_dir)
        pipeline = Pipeline(settings, http, sender)
        if backfill_since is not None:
            failed = await pipeline.run_backfill(backfill_since)
            logger.info("backfill finished, failed users=%d", failed)
            return 1 if failed else 0
        # NOTE: "zhihu-monitor started" / "next fire" wording is a contract
        # with maintain/verify.sh grep assertions; change both together.
        logger.info(
            "zhihu-monitor started: users=%d chats=%d interval=%dmin dry_run=%s",
            len(settings.targets),
            len(settings.unique_chat_ids),
            settings.interval_minutes,
            dry_run,
        )
        if once:
            await pipeline.run_once()
            logger.info("single round finished")
            return 0

        health = HealthStore(settings.data_dir / "health.json", read_only=dry_run)
        users = len(settings.targets)
        health.write(
            status="starting", cycle=RoundResult(users=users).cycle,
            next_cycle_at=None, last_error=None,
        )
        interval = settings.interval_minutes * 60
        while True:
            try:
                result = await pipeline.run_once()
            except Exception as e:
                # A failed round must not kill the service; next round retries
                logger.exception("monitoring round failed")
                result = RoundResult(
                    users=users, crashed_users=users, last_error=f"{type(e).__name__}: {e}"
                )
            next_at = now_beijing() + timedelta(seconds=interval)
            write_health(health, result, next_at)
            logger.info("next fire at %s (in %ds)", next_at.strftime("%Y-%m-%d %H:%M:%S"), interval)
            await asyncio.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor Zhihu users, push Feishu cards")
    parser.add_argument("--config", default="config.yaml", help="path to config.yaml")
    parser.add_argument("--once", action="store_true", help="run one round and exit")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="fetch and build cards but write/send nothing (no app credentials needed)",
    )
    parser.add_argument(
        "--backfill-since", type=parse_since, metavar="'YYYY-MM-DD[ HH:MM]'",
        help="one-off: push content created since this Beijing time that history "
        "has not seen, then exit",
    )
    parser.add_argument(
        "--list-chats", action="store_true",
        help="list chats the bot has joined (chat_id<TAB>name) and exit",
    )
    parser.add_argument(
        "--self-check", action="store_true",
        help="validate config and environment offline, then exit (0 = ok)",
    )
    args = parser.parse_args()

    try:
        settings = load_settings(args.config)
    except RuntimeError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1

    if args.self_check:
        logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
        problems = find_problems(settings, args.config)
        for problem in problems:
            logger.error("self-check: %s", problem)
        if not problems:
            logger.info("self-check passed")
        return 1 if problems else 0

    if args.list_chats:
        from src.chats import list_chats

        for chat_id, name in list_chats(build_lark_client(settings)):
            print(f"{chat_id}\t{name}")
        return 0

    log.setup(settings.log_dir)

    # Startup validation: a missing/broken cookie file is fatal (DESIGN.md)
    try:
        load_cookie_header(settings.cookie_file)
    except RuntimeError:
        logger.critical("cookie validation failed", exc_info=True)
        return 1

    try:
        return asyncio.run(
            _run(
                settings,
                once=args.once,
                dry_run=args.dry_run,
                backfill_since=args.backfill_since,
            )
        )
    except KeyboardInterrupt:
        logger.info("zhihu-monitor stopped by user")
    return 0


if __name__ == "__main__":
    sys.exit(main())
