"""Refresh the zhihu cookie file from the local Chrome profile.

Ported from feishu-link's production-validated approach: a real, human
logged-in browser is the only reliable cookie source (periodic Playwright
visits were empirically shown NOT to renew session cookies). We extract
Chrome's cookies via yt-dlp (macOS Keychain decryption), filter to
zhihu.com, require the login anchor z_c0, and atomically rewrite the
Netscape file the monitor reads each round.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from src.config import Settings
from src.cookies import LOGIN_ANCHOR, domain_matches

logger = logging.getLogger(__name__)

_REQUIRED_NAMES = frozenset({LOGIN_ANCHOR})
_PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class RefreshResult:
    """Outcome of one attempt. Empty reason means success; see DESIGN.md for the codes."""

    reason: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return not self.reason


# Module-level throttle: at most one extraction per min_interval per process
_last_refresh: float | None = None

# Chrome extraction can block on a macOS Keychain authorization dialog; a
# round must not hang forever waiting for a human to click "Allow".
_EXTRACT_TIMEOUT_SECONDS = 60


# Chrome stores expiry as microseconds since 1601-01-01; yt-dlp passes it
# through unconverted. Anything this large cannot be unix seconds.
_CHROME_EPOCH_OFFSET = 11644473600
_CHROME_TIME_THRESHOLD = 10**14


def to_unix_expiry(expires: int | float | None) -> int:
    """Normalize a cookie expiry to unix seconds (0 = session cookie)."""
    if not expires:
        return 0
    if expires > _CHROME_TIME_THRESHOLD:
        return int(expires / 1_000_000 - _CHROME_EPOCH_OFFSET)
    return int(expires)


def _extract_chrome_cookies_sync(chrome_profile: str) -> tuple[list[dict], bool]:
    """Decrypt Chrome's cookie store.

    Returns:
        (zhihu cookies as dicts, whether the Keychain refused the password).
    """
    from yt_dlp.cookies import YDLLogger, extract_cookies_from_browser

    denied = False

    class _Logger(YDLLogger):
        # yt-dlp reports a refused Keychain read only as this warning
        def warning(self, message, only_once=False):
            nonlocal denied
            if "find-generic-password" in message:
                denied = True

        def info(self, message):
            pass

        def error(self, message):
            pass

    jar = extract_cookies_from_browser("chrome", chrome_profile or None, _Logger())
    cookies: list[dict] = []
    for c in jar:
        if not c.domain or not domain_matches(c.domain):
            continue
        cookies.append({
            "domain": c.domain,
            "path": c.path or "/",
            "secure": bool(c.secure),
            "expires": to_unix_expiry(c.expires),
            "name": c.name,
            "value": c.value or "",
            "httpOnly": bool(c._rest and ("HTTPOnly" in c._rest or "httponly" in c._rest)),
        })
    return cookies, denied


def write_netscape(cookies: list[dict], target: Path) -> None:
    """Atomically write cookies to a Netscape-format file (feishu-link convention)."""
    lines = [
        "# Netscape HTTP Cookie File",
        "# Written by zhihu-monitor cookie refresh. Do not edit by hand.",
    ]
    for c in cookies:
        domain, name = c.get("domain", ""), c.get("name", "")
        if not domain or not name:
            continue
        prefix = "#HttpOnly_" if c.get("httpOnly") else ""
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if c.get("secure") else "FALSE"
        expires = c.get("expires", 0)
        expiry = int(expires) if isinstance(expires, int | float) and expires > 0 else 0
        lines.append(
            f"{prefix}{domain}\t{include_sub}\t{c.get('path', '/')}\t"
            f"{secure}\t{expiry}\t{name}\t{c.get('value', '')}"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target.parent, prefix=".cookies-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _extract_command(chrome_profile: str) -> list[str]:
    return [sys.executable, "-m", "src.cookie_refresh", chrome_profile]


def _kill_group(pid: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


async def _extract_in_subprocess(chrome_profile: str) -> dict:
    """Run the extraction in its own process group and kill all of it on timeout.

    It must not run in a thread: a thread blocked on the Keychain dialog can
    never be reclaimed, and enough of them exhaust the default executor that
    DNS lookups and Feishu sends also use.

    Raises:
        TimeoutError: If extraction exceeds the timeout.
        RuntimeError: If the child dies without a valid result.
    """
    proc = await asyncio.create_subprocess_exec(
        *_extract_command(chrome_profile),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=_PROJECT_ROOT,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=_EXTRACT_TIMEOUT_SECONDS
        )
    finally:
        # Also covers cancellation; `security` is a grandchild, so kill the group
        if proc.returncode is None:
            _kill_group(proc.pid)
            await proc.wait()
    try:
        return json.loads(stdout)
    except ValueError as e:
        tail = stderr.decode(errors="replace").strip()[-300:]
        raise RuntimeError(f"extractor exited {proc.returncode}: {tail}") from e


async def refresh_from_chrome(
    settings: Settings, *, dry_run: bool = False
) -> RefreshResult | None:
    """Extract zhihu cookies from Chrome and rewrite the cookie file.

    Any failure logs WARNING and the caller proceeds with the existing file.
    dry_run extracts and validates but does not write.

    Returns:
        The outcome, or None when throttled (nothing was attempted).
    """
    global _last_refresh
    min_interval = settings.cookie_refresh_min_interval_minutes * 60
    now = time.monotonic()
    if _last_refresh is not None and now - _last_refresh < min_interval:
        return None
    _last_refresh = now  # set before attempting so failures can't hammer Chrome

    result = await _refresh(settings, dry_run=dry_run)
    if not result.ok:
        logger.warning(
            "Cookie refresh failed (%s), keeping old file: %s", result.reason, result.detail
        )
    return result


async def _refresh(settings: Settings, *, dry_run: bool) -> RefreshResult:
    try:
        payload = await _extract_in_subprocess(settings.cookie_refresh_chrome_profile)
    except TimeoutError:
        return RefreshResult(
            "keychain_timeout",
            f"no answer after {_EXTRACT_TIMEOUT_SECONDS}s, likely a pending Keychain dialog; "
            "click Always Allow on this machine",
        )
    except (OSError, RuntimeError) as e:
        return RefreshResult("error", str(e))

    if payload.get("reason"):
        return RefreshResult(payload["reason"], payload.get("detail", ""))

    cookies = payload["cookies"]
    missing = _REQUIRED_NAMES - {c["name"] for c in cookies if c["value"]}
    if missing:
        # Without the Keychain password yt-dlp silently drops every encrypted
        # cookie, which looks exactly like a logged-out Chrome.
        if payload.get("keychain_denied"):
            return RefreshResult(
                "keychain_denied",
                "Keychain refused access (expected when run over SSH; otherwise re-authorize)",
            )
        return RefreshResult(
            "not_logged_in",
            f"{sorted(missing)} missing from Chrome; log in to zhihu.com in Chrome there",
        )

    if dry_run:
        logger.info("[dry-run] Chrome has %d zhihu cookies incl z_c0; not writing", len(cookies))
        return RefreshResult()

    try:
        write_netscape(cookies, settings.cookie_file)
    except OSError as e:
        return RefreshResult("error", f"failed to write {settings.cookie_file}: {e}")
    logger.info("Cookie refresh: wrote %d zhihu cookies from Chrome", len(cookies))
    return RefreshResult()


def _child_main(chrome_profile: str) -> None:
    """Child entrypoint: write one JSON object to stdout for the parent."""
    # The parent normally kills this group; if the parent died first (service
    # stopped mid-extraction), do it ourselves so `security` is not orphaned.
    signal.signal(signal.SIGALRM, lambda *_: _kill_group(os.getpgrp()))
    signal.alarm(_EXTRACT_TIMEOUT_SECONDS + 10)

    try:
        cookies, keychain_denied = _extract_chrome_cookies_sync(chrome_profile)
        payload = {"cookies": cookies, "keychain_denied": keychain_denied}
    except FileNotFoundError as e:
        payload = {"reason": "no_chrome", "detail": str(e)}
    except Exception as e:
        payload = {"reason": "error", "detail": f"{type(e).__name__}: {e}"}
    json.dump(payload, sys.stdout)


if __name__ == "__main__":
    _child_main(sys.argv[1] if len(sys.argv) > 1 else "")
