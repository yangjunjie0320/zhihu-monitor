"""Netscape cookie file parsing and z_c0-based expiry checking."""

from __future__ import annotations

import http.cookiejar
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

COOKIE_DOMAIN = "zhihu.com"
LOGIN_ANCHOR = "z_c0"  # Zhihu session cookie; its presence/expiry defines login state


def domain_matches(cookie_domain: str, wanted: str = COOKIE_DOMAIN) -> bool:
    d = cookie_domain.lstrip(".")
    return d == wanted or d.endswith("." + wanted)


def load_cookie_header(cookie_file: Path) -> str:
    """Parse a Netscape-format cookie file into an httpx Cookie header string.

    Raises:
        RuntimeError: If the file is missing, unreadable, or yields no cookies.
    """
    if not cookie_file.exists():
        raise RuntimeError(f"cookie file not found: {cookie_file}")

    pairs: list[str] = []
    try:
        with open(cookie_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                # #HttpOnly_ prefix is data, not a comment (Netscape convention)
                if line.startswith("#HttpOnly_"):
                    line = line.removeprefix("#HttpOnly_")
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 7:
                    continue
                name, value = parts[5], parts[6]
                pairs.append(f"{name}={value}")
    except OSError as e:
        raise RuntimeError(f"failed to read cookie file {cookie_file}") from e

    if not pairs:
        raise RuntimeError(f"no cookies parsed from {cookie_file}")

    logger.debug("Loaded %d cookies from %s", len(pairs), cookie_file)
    return "; ".join(pairs)


def login_anchor_expires(cookie_file: Path) -> int | None:
    """Unix expiry of the z_c0 cookie, or None if the file/cookie is absent."""
    jar = http.cookiejar.MozillaCookieJar(str(cookie_file))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except (OSError, http.cookiejar.LoadError):
        return None
    for c in jar:
        if c.name == LOGIN_ANCHOR and domain_matches(c.domain or ""):
            return int(c.expires) if c.expires else 0
    return None


def days_until_expiry(cookie_file: Path, threshold_days: int) -> int | None:
    """Days until the z_c0 login cookie expires, judged by its real expires field.

    Returns:
        Remaining days (>= 0, 0 also when z_c0 is missing) if within
        threshold_days of expiry, else None.
    """
    expires = login_anchor_expires(cookie_file)
    if expires is None or expires <= 0:
        # No login anchor at all: treat as already expired
        return 0
    remaining = expires - time.time()
    if remaining < threshold_days * 86400:
        return max(0, int(remaining / 86400))
    return None
