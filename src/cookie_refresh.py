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
import logging
import os
import tempfile
import time
from pathlib import Path

from src.config import Settings
from src.cookies import LOGIN_ANCHOR, domain_matches

logger = logging.getLogger(__name__)

_REQUIRED_NAMES = frozenset({LOGIN_ANCHOR})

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


def _extract_chrome_cookies_sync(chrome_profile: str) -> list[dict]:
    """Decrypt Chrome's cookie store and return zhihu cookies as dicts."""
    from yt_dlp.cookies import extract_cookies_from_browser

    jar = extract_cookies_from_browser("chrome", chrome_profile or None)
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
    return cookies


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


async def refresh_from_chrome(settings: Settings, *, dry_run: bool = False) -> bool:
    """Extract zhihu cookies from Chrome and rewrite the cookie file.

    Throttled; any failure logs WARNING and returns False so the caller
    proceeds with the existing file. dry_run extracts and validates but
    does not write.
    """
    global _last_refresh
    min_interval = settings.cookie_refresh_min_interval_minutes * 60
    now = time.monotonic()
    if _last_refresh is not None and now - _last_refresh < min_interval:
        return False
    _last_refresh = now  # set before attempting so failures can't hammer Chrome

    try:
        cookies = await asyncio.wait_for(
            asyncio.to_thread(
                _extract_chrome_cookies_sync, settings.cookie_refresh_chrome_profile
            ),
            timeout=_EXTRACT_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.warning(
            "Cookie refresh: Chrome extraction timed out after %ds -- likely a "
            "pending Keychain authorization dialog; keeping old file",
            _EXTRACT_TIMEOUT_SECONDS,
        )
        return False
    except Exception as e:
        logger.warning("Cookie refresh: Chrome extraction failed, keeping old file: %s", e)
        return False

    names = {c["name"] for c in cookies}
    missing = _REQUIRED_NAMES - names
    if missing:
        logger.warning(
            "Cookie refresh: %s missing from Chrome (not logged in?) -- "
            "log in to zhihu.com in Chrome on this machine; keeping old file",
            sorted(missing),
        )
        return False

    if dry_run:
        logger.info("[dry-run] Chrome has %d zhihu cookies incl z_c0; not writing", len(cookies))
        return True

    try:
        write_netscape(cookies, settings.cookie_file)
    except OSError as e:
        logger.warning("Cookie refresh: failed to write %s: %s", settings.cookie_file, e)
        return False
    logger.info("Cookie refresh: wrote %d zhihu cookies from Chrome", len(cookies))
    return True
