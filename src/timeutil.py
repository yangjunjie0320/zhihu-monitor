"""Beijing timezone helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

BEIJING_TZ = timezone(timedelta(hours=8))


def timestamp_to_beijing(ts: int | float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC).astimezone(BEIJING_TZ)


def now_beijing() -> datetime:
    return datetime.now(BEIJING_TZ)
