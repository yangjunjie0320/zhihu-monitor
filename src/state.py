"""Runtime state in a single human-inspectable JSON file (atomic writes).

Layout:
{
  "last_cookie_reminder": "<iso>",
  "failures": {"fetch": N, "cookie_refresh": N},        # consecutive, global
  "last_alert": {"fetch": "<iso>", "cookie_refresh": "<iso>"},
  "users": {
    "<uid>": {
      "last_check": "<iso>",
      "last_new_content": "<iso>",
      "last_error_report": "<iso>",
      "errors": [{"time": "<iso>", "message": "..."}],   # 24h TTL on read
      "auth_failures": {"count": N, "updated": "<iso>"}  # stale after 24h
    }
  }
}
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

from src.timeutil import now_beijing

logger = logging.getLogger(__name__)

_ERROR_TTL = timedelta(hours=24)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


class StateStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict = {"users": {}}
        if path.exists():
            try:
                with open(path, encoding="utf-8") as f:
                    self._data = json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("Failed to load state %s, starting fresh: %s", path, e)
        self._data.setdefault("users", {})

    def _persist(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self._path)

    def _user(self, uid: str) -> dict:
        return self._data["users"].setdefault(uid, {})

    # --- timestamps ---

    def set_last_check(self, uid: str) -> None:
        self._user(uid)["last_check"] = now_beijing().isoformat()
        self._persist()

    def get_last_new_content(self, uid: str) -> datetime | None:
        return _parse_time(self._user(uid).get("last_new_content"))

    def set_last_new_content(self, uid: str) -> None:
        self._user(uid)["last_new_content"] = now_beijing().isoformat()
        self._persist()

    # --- errors (24h TTL) ---

    def get_errors(self, uid: str) -> list[str]:
        cutoff = now_beijing() - _ERROR_TTL
        entries = self._user(uid).get("errors", [])
        fresh = [e for e in entries if (_parse_time(e.get("time")) or cutoff) > cutoff]
        if len(fresh) != len(entries):
            self._user(uid)["errors"] = fresh
            self._persist()
        return [e["message"] for e in fresh]

    def add_error(self, uid: str, message: str) -> None:
        if message in self.get_errors(uid):
            return
        self._user(uid).setdefault("errors", []).append(
            {"time": now_beijing().isoformat(), "message": message}
        )
        self._persist()

    def clear_errors(self, uid: str) -> None:
        self._user(uid).pop("errors", None)
        self._persist()

    # --- consecutive auth failures (transient 401 debounce) ---

    def bump_auth_failures(self, uid: str) -> int:
        count = self.get_auth_failures(uid) + 1
        self._user(uid)["auth_failures"] = {
            "count": count,
            "updated": now_beijing().isoformat(),
        }
        self._persist()
        return count

    def get_auth_failures(self, uid: str) -> int:
        entry = self._user(uid).get("auth_failures")
        if not entry:
            return 0
        updated = _parse_time(entry.get("updated"))
        # A long outage should not leave a stale counter to trip the threshold later
        if updated is None or now_beijing() - updated > _ERROR_TTL:
            return 0
        return int(entry.get("count", 0))

    def reset_auth_failures(self, uid: str) -> None:
        if self._user(uid).pop("auth_failures", None) is not None:
            self._persist()

    # --- service-wide consecutive failures (kind: "fetch" | "cookie_refresh") ---

    def bump_failures(self, kind: str) -> int:
        count = self.get_failures(kind) + 1
        self._data.setdefault("failures", {})[kind] = count
        self._persist()
        return count

    def get_failures(self, kind: str) -> int:
        return int(self._data.get("failures", {}).get(kind, 0))

    def reset_failures(self, kind: str) -> None:
        if self._data.get("failures", {}).pop(kind, None) is not None:
            self._persist()

    def should_send_alert(self, kind: str, interval_hours: int) -> bool:
        last = _parse_time(self._data.get("last_alert", {}).get(kind))
        return last is None or now_beijing() - last > timedelta(hours=interval_hours)

    def set_last_alert(self, kind: str) -> None:
        self._data.setdefault("last_alert", {})[kind] = now_beijing().isoformat()
        self._persist()

    # --- rate-limit helpers ---

    def should_send_silence_reminder(self, uid: str, silence_hours: int) -> bool:
        last = self.get_last_new_content(uid)
        if last is None:
            return False  # first run: nothing seen yet, don't alert
        return now_beijing() - last > timedelta(hours=silence_hours)

    def should_send_error_report(self, uid: str, interval_hours: int) -> bool:
        if not self.get_errors(uid):
            return False
        last = _parse_time(self._user(uid).get("last_error_report"))
        return last is None or now_beijing() - last > timedelta(hours=interval_hours)

    def set_last_error_report(self, uid: str) -> None:
        self._user(uid)["last_error_report"] = now_beijing().isoformat()
        self._persist()

    def should_send_cookie_reminder(self, interval_days: int) -> bool:
        last = _parse_time(self._data.get("last_cookie_reminder"))
        return last is None or now_beijing() - last > timedelta(days=interval_days)

    def set_last_cookie_reminder(self) -> None:
        self._data["last_cookie_reminder"] = now_beijing().isoformat()
        self._persist()
