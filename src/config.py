"""Settings loaded from config.yaml. Sole config reader."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import yaml

from src.models import MonitorTarget

_PATH_DEFAULTS = {
    "cookie_file": "cookies/zhihu.com_cookies.txt",
    "data_dir": "data",
    "log_dir": "logs",
}


@dataclass(frozen=True)
class Settings:
    targets: tuple[MonitorTarget, ...]
    cookie_file: Path
    data_dir: Path
    log_dir: Path
    app_id: str = ""
    app_secret: str = ""
    interval_minutes: int = 11
    debug_mode: bool = False
    archive_max_days: int = 30
    silence_hours: int = 72
    error_report_interval_hours: int = 24
    cookie_reminder_interval_days: int = 5
    auth_failure_threshold: int = 3
    fetch_failure_threshold: int = 3
    cookie_refresh_failure_threshold: int = 3
    monitor_activities: bool = False
    cookie_expiry_threshold_days: int = 7
    cookie_refresh_enabled: bool = True
    cookie_refresh_chrome_profile: str = ""
    cookie_refresh_min_interval_minutes: int = 60

    @property
    def unique_chat_ids(self) -> list[str]:
        """All chat ids across targets, deduplicated, order preserved."""
        return list(dict.fromkeys(cid for t in self.targets for cid in t.chat_ids))


def load_settings(config_path: str | Path) -> Settings:
    """Parse config.yaml into a frozen Settings.

    Relative paths resolve against the config file's directory.
    Unknown keys are an error so typos cannot silently disable options.
    """
    path = Path(config_path).resolve()
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except OSError as e:
        raise RuntimeError(f"cannot read config file {path}") from e

    known = {f.name for f in fields(Settings)}
    unknown = set(data) - known
    if unknown:
        raise RuntimeError(f"unknown config keys in {path}: {sorted(unknown)}")

    raw_targets = data.get("targets") or []
    if not raw_targets:
        raise RuntimeError(f"no targets configured in {path}")
    try:
        # chat_ids may be empty at load time (--list-chats is how you discover
        # them); sending validates non-empty at startup instead.
        targets = tuple(
            MonitorTarget(
                user_id=t["user_id"],
                chat_ids=tuple(t.get("chat_ids") or ()),
                user_name=t.get("user_name", ""),
            )
            for t in raw_targets
        )
    except (KeyError, TypeError) as e:
        raise RuntimeError(f"invalid target entry in {path}") from e
    if len({t.user_id for t in targets}) != len(targets):
        raise RuntimeError(f"duplicate user_id in targets in {path} (use chat_ids to fan out)")

    base = path.parent
    kwargs: dict = {"targets": targets}
    for key, default in _PATH_DEFAULTS.items():
        p = Path(data.get(key, default))
        kwargs[key] = p if p.is_absolute() else base / p
    for f in fields(Settings):
        if f.name in kwargs or f.name == "targets":
            continue
        if f.name in data:
            kwargs[f.name] = data[f.name]

    return Settings(**kwargs)
