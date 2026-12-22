"""Offline checks for --self-check: no network, no messages, no state writes."""

from __future__ import annotations

import shutil
import stat
from pathlib import Path

from src.atomic_json import AtomicJsonError, load_json_object
from src.config import Settings
from src.cookies import load_cookie_header


def find_problems(settings: Settings, config_path: str | Path) -> list[str]:
    """Return human-readable problems; an empty list means the service can start."""
    problems: list[str] = []

    mode = stat.S_IMODE(Path(config_path).stat().st_mode)
    if mode != 0o600:
        problems.append(f"{config_path} mode is {mode:o}, expected 600 (it holds app_secret)")
    if not settings.app_id or not settings.app_secret:
        problems.append("app_id and app_secret must be configured")
    missing = [t.user_id for t in settings.targets if not t.chat_ids]
    if missing:
        problems.append(f"targets missing chat_ids: {missing}")

    try:
        load_cookie_header(settings.cookie_file)
    except RuntimeError as e:
        problems.append(str(e))

    for name in ("state.json", "health.json"):
        try:
            load_json_object(settings.data_dir / name)
        except AtomicJsonError as e:
            problems.append(str(e))

    if settings.cookie_refresh_enabled and shutil.which("security") is None:
        problems.append("`security` command not found, required by cookie_refresh_enabled")
    return problems
