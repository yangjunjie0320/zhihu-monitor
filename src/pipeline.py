"""One monitoring round: refresh cookies -> fetch -> classify -> diff -> archive -> notify."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import httpx

from src import card
from src.archive import Archive
from src.config import Settings
from src.cookie_refresh import refresh_from_chrome
from src.cookies import days_until_expiry, load_cookie_header
from src.history import ContentHistory
from src.models import MonitorTarget
from src.sender import Sender
from src.state import StateStore
from src.timeutil import now_beijing
from src.zhihu import ZhihuClient

logger = logging.getLogger(__name__)

BACKFILL_CARD_SIZE = 10


@dataclass
class RoundResult:
    """What one round did; main.py turns it into health.json."""

    users: int = 0
    attempted: int = 0  # requests
    failed: int = 0
    non_auth_failed: int = 0
    new: int = 0
    updated: int = 0
    crashed_users: int = 0  # unexpected exceptions, not upstream errors
    refresh_failures: int = 0  # consecutive
    refresh_failing: bool = False  # past the alert threshold
    last_error: str = ""

    @property
    def status(self) -> str:
        if self.crashed_users:
            return "failed"
        if self.failed or self.refresh_failing:
            return "degraded"
        return "healthy"

    @property
    def cycle(self) -> dict[str, int]:
        return {
            "users": self.users,
            "attempted": self.attempted,
            "succeeded": self.attempted - self.failed,
            "failed": self.failed,
            "new": self.new,
            "updated": self.updated,
            "crashed_users": self.crashed_users,
            "refresh_failures": self.refresh_failures,
        }


class Pipeline:
    """Runs monitoring rounds.

    With dry_run=True (sender is None) nothing is written or sent: no
    history/state/archive/sent records, no cookie-file writes, no messages —
    fetch and log only.
    """

    def __init__(self, settings: Settings, http: httpx.AsyncClient, sender: Sender | None) -> None:
        self._settings = settings
        self._http = http
        self._sender = sender
        self._dry_run = sender is None
        self._state = StateStore(settings.data_dir / "state.json")
        self._history = ContentHistory(settings.data_dir)
        self._archive = Archive(settings.data_dir)

    async def _notify(self, chat_ids: tuple[str, ...] | list[str], payload: dict) -> bool:
        """Send a card to chats, or log it in dry-run. Send failures are
        logged inside Sender, never raised: one chat failing must not block others.

        Returns whether at least one chat received it."""
        if self._sender is None:
            logger.info(
                "[dry-run] would send [%s] -> %s: %s",
                card.card_title(payload), list(chat_ids), card.card_text(payload),
            )
            return False
        return await self._sender.send(list(chat_ids), payload) > 0

    async def _send_cookie_reminder(self, days_left: int) -> None:
        """Cookie reminder to all chats, rate limited globally."""
        if not self._state.should_send_cookie_reminder(
            self._settings.cookie_reminder_interval_days
        ):
            logger.debug("Cookie reminder suppressed by rate limit")
            return
        logger.warning("Sending cookie reminder (days_left=%d)", days_left)
        await self._notify(self._settings.unique_chat_ids, card.cookie_card(days_left))
        if not self._dry_run:
            self._state.set_last_cookie_reminder()

    async def _alert(self, kind: str, payload: dict) -> None:
        """Service-wide alert to all chats, rate limited per kind."""
        if not self._state.should_send_alert(kind, self._settings.error_report_interval_hours):
            logger.debug("Alert %s suppressed by rate limit", kind)
            return
        logger.warning("Sending %s alert", kind)
        # A network outage can take Feishu down too: only a delivered alert
        # starts the rate limit, otherwise retry next round.
        if await self._notify(self._settings.unique_chat_ids, payload):
            self._state.set_last_alert(kind)

    async def _refresh_cookies(self, result: RoundResult) -> None:
        """Best-effort refresh; repeated failures alert before the old cookie dies."""
        refresh = await refresh_from_chrome(self._settings, dry_run=self._dry_run)
        if self._dry_run:
            return
        kind = "cookie_refresh"
        if refresh is not None and refresh.ok:
            self._state.reset_failures(kind)
        elif refresh is not None:
            self._state.bump_failures(kind)

        # Throttled rounds keep reporting the last known streak
        result.refresh_failures = self._state.get_failures(kind)
        result.refresh_failing = (
            result.refresh_failures >= self._settings.cookie_refresh_failure_threshold
        )
        if refresh is not None and not refresh.ok:
            result.last_error = f"cookie refresh {refresh.reason}: {refresh.detail}"
            if result.refresh_failing:
                await self._alert(kind, card.refresh_failed_card(
                    result.refresh_failures, refresh.reason, refresh.detail
                ))

    async def _check_outage(self, result: RoundResult) -> None:
        """Alert when every request failed for several rounds in a row.

        Pure auth failures are left to the cookie card.
        """
        if self._dry_run or not result.attempted:
            return
        if result.failed < result.attempted:
            self._state.reset_failures("fetch")
            return
        count = self._state.bump_failures("fetch")
        logger.warning(
            "All %d requests failed this round (%d in a row): %s",
            result.attempted, count, result.last_error,
        )
        if count >= self._settings.fetch_failure_threshold and result.non_auth_failed:
            await self._alert("fetch", card.outage_card(count, result.last_error))

    def _handle_auth_errors(self, uid: str, errors: list[tuple[str, bool]]) -> bool:
        """Debounce transient 401s. Returns True when the failure is sustained
        past the threshold and a cookie reminder is warranted."""
        if not any(critical for _, critical in errors):
            if not self._dry_run:
                self._state.reset_auth_failures(uid)
            return False

        if self._dry_run:
            logger.warning("[dry-run] auth error for %s (debounce counter untouched)", uid)
            return False

        count = self._state.bump_auth_failures(uid)
        threshold = self._settings.auth_failure_threshold
        if count < threshold:
            logger.warning(
                "Auth error for %s (%d/%d consecutive) -- likely transient, suppressing card",
                uid, count, threshold,
            )
            return False

        logger.warning(
            "Auth error for %s persisted %d consecutive rounds (>=%d) -- "
            "treating as cookie invalidation", uid, count, threshold,
        )
        for message, critical in errors:
            if critical:
                self._state.add_error(uid, message)
        return True

    async def _process_user(
        self, target: MonitorTarget, client: ZhihuClient, result: RoundResult
    ) -> None:
        uid = target.user_id
        display = target.display_name
        logger.info("Processing user %s (%s) for %d chats", uid, display, len(target.chat_ids))

        items, errors = await client.fetch_all(uid)
        result.attempted += client.kind_count
        result.failed += len(errors)
        result.non_auth_failed += sum(not critical for _, critical in errors)
        if errors:
            result.last_error = errors[-1][0]

        if self._handle_auth_errors(uid, errors):
            await self._send_cookie_reminder(0)

        if self._dry_run:
            new_items, updated_items = self._history.diff_batch(uid, items)
        else:
            new_items, updated_items = self._history.record_batch(uid, items)
        result.new += len(new_items)
        result.updated += len(updated_items)

        if new_items:
            logger.info("Found %d new items for %s (%s)", len(new_items), display, uid)
            for item in new_items:
                if not self._dry_run:
                    self._archive.save(item)
            await self._notify(target.chat_ids, card.new_content_card(new_items, display))
            if not self._dry_run:
                self._state.set_last_new_content(uid)

        if updated_items:
            # Updated content is archived only, no card (kept from the old version)
            logger.info("Found %d updated items for %s (%s)", len(updated_items), display, uid)
            for item in updated_items:
                if not self._dry_run:
                    self._archive.save(item, version=self._history.version_count(uid, item.id))

        if not new_items and not updated_items:
            if errors:
                logger.warning(
                    "No changes seen for %s (%s), but %d/%d requests failed",
                    display, uid, len(errors), client.kind_count,
                )
            else:
                logger.info("No changes for %s (%s)", display, uid)
            # Never claim "running normally" on a round that could not look
            if not errors and self._state.should_send_silence_reminder(
                uid, self._settings.silence_hours
            ):
                logger.info("Sending heartbeat for %s", display)
                await self._notify(
                    target.chat_ids,
                    card.heartbeat_card(display, self._settings.silence_hours),
                )
                if not self._dry_run:
                    # Reset the clock so the next heartbeat is one silence window away
                    self._state.set_last_new_content(uid)

        if not self._dry_run:
            self._state.set_last_check(uid)

        if self._state.should_send_error_report(uid, self._settings.error_report_interval_hours):
            user_errors = self._state.get_errors(uid)
            logger.info("Sending error report for %s (%d errors)", uid, len(user_errors))
            await self._notify(target.chat_ids, card.error_card(uid, user_errors))
            if not self._dry_run:
                self._state.set_last_error_report(uid)
                self._state.clear_errors(uid)

        if self._settings.debug_mode:
            info = {
                "total_items": len(items),
                "new_items": len(new_items),
                "updated_items": len(updated_items),
                "errors": len(errors),
                "time": now_beijing().strftime("%Y-%m-%d %H:%M:%S"),
            }
            await self._notify(target.chat_ids, card.debug_card(uid, info))

    async def run_backfill(self, since: datetime) -> int:
        """Fetch everything created since `since` and push what history has not seen.

        Aborts a user on any fetch error (including 401) without writing or
        sending, so a partial page never gets recorded as "seen". Never touches
        state.json: the live service may be running alongside.

        Returns:
            Number of users that failed (0 means all succeeded).
        """
        settings = self._settings
        if settings.cookie_refresh_enabled:
            await refresh_from_chrome(settings, dry_run=self._dry_run)
        cookie_header = load_cookie_header(settings.cookie_file)
        client = ZhihuClient(
            self._http, cookie_header, include_activities=settings.monitor_activities
        )
        since_ts = int(since.timestamp())
        logger.info("Backfill since %s", since.strftime("%Y-%m-%d %H:%M %z"))

        failed = 0
        for target in settings.targets:
            uid, display = target.user_id, target.display_name
            try:
                items, errors = await client.fetch_since(uid, since_ts)
                if errors:
                    failed += 1
                    logger.error(
                        "Backfill aborted for %s, nothing written or sent: %s",
                        uid, "; ".join(msg for msg, _ in errors),
                    )
                    continue

                if self._dry_run:
                    new_items, updated_items = self._history.diff_batch(uid, items)
                else:
                    new_items, updated_items = self._history.record_batch(uid, items)
                logger.info(
                    "Backfill %s (%s): fetched %d, new %d, updated %d",
                    display, uid, len(items), len(new_items), len(updated_items),
                )
                if not self._dry_run:
                    for item in new_items:
                        self._archive.save(item)
                    for item in updated_items:
                        self._archive.save(
                            item, version=self._history.version_count(uid, item.id)
                        )

                new_items.sort(key=lambda i: i.created_time)
                for start in range(0, len(new_items), BACKFILL_CARD_SIZE):
                    chunk = new_items[start:start + BACKFILL_CARD_SIZE]
                    await self._notify(
                        target.chat_ids, card.new_content_card(chunk, display, tag="[补发]")
                    )
            except Exception:
                failed += 1
                logger.exception("Backfill failed for %s", uid)
        return failed

    async def run_once(self) -> RoundResult:
        """One full round over all configured users.

        Raises:
            RuntimeError: If the cookie file is missing or unparseable.
        """
        settings = self._settings
        result = RoundResult(users=len(settings.targets))

        # Best-effort refresh from Chrome first (throttled, failures keep old file)
        if settings.cookie_refresh_enabled:
            await self._refresh_cookies(result)

        # Re-read cookies every round so a refresh needs no restart
        cookie_header = load_cookie_header(settings.cookie_file)

        days_left = days_until_expiry(
            settings.cookie_file, settings.cookie_expiry_threshold_days
        )
        if days_left is not None:
            logger.warning("Login cookie z_c0 expires in about %d days", days_left)
            await self._send_cookie_reminder(days_left)

        client = ZhihuClient(
            self._http, cookie_header, include_activities=settings.monitor_activities
        )
        for target in settings.targets:
            try:
                await self._process_user(target, client, result)
            except Exception as e:
                # One user failing must not block the others
                logger.exception("Failed to process user %s", target.user_id)
                result.crashed_users += 1
                result.last_error = f"{target.user_id}: {type(e).__name__}: {e}"

        await self._check_outage(result)

        if not self._dry_run:
            self._archive.cleanup(settings.archive_max_days)
        return result
