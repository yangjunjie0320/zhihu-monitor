"""Netscape cookie file parsing and mtime-based expiry estimation."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)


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


def days_until_expiry(cookie_file: Path, lifetime_days: int, threshold_days: int) -> int | None:
    """Estimate remaining cookie lifetime from file mtime + lifetime_days.

    The expires fields inside the file are not trusted (Zhihu invalidates
    cookies server-side well before the nominal expiry).

    Returns:
        Remaining days (>= 0) if within threshold_days of expiry, else None.
    """
    try:
        mtime = cookie_file.stat().st_mtime
    except OSError:
        return 0

    now = datetime.now(UTC).timestamp()
    remaining = mtime + lifetime_days * 86400 - now
    if remaining < threshold_days * 86400:
        return max(0, int(remaining / 86400))
    return None
