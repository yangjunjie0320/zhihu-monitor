"""Item archive: {data_dir}/archive/{date}/{type}/{id}.json, age-based cleanup."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from src.models import Item
from src.timeutil import now_beijing

logger = logging.getLogger(__name__)


class Archive:
    def __init__(self, data_dir: Path) -> None:
        self._archive_dir = data_dir / "archive"

    def save(self, item: Item, version: int | None = None) -> Path:
        date_str = item.created_time.strftime("%Y-%m-%d")
        type_dir = self._archive_dir / date_str / item.content_type.value
        type_dir.mkdir(parents=True, exist_ok=True)
        path = type_dir / f"{item.id}.json"

        data = {
            "item_id": item.id,
            "content_type": item.content_type.value,
            "title": item.title,
            "url": item.url,
            "summary": item.summary,
            "created_time": item.created_time.isoformat(),
            "content_hash": item.content_hash,
            "archived_at": now_beijing().isoformat(),
        }
        if version is not None:
            data["version"] = version

        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.debug("Archived %s to %s", item.id, path)
        return path

    def cleanup(self, max_age_days: int) -> int:
        """Remove archive files older than max_age_days; prune empty dirs."""
        if not self._archive_dir.exists():
            return 0

        cutoff = time.time() - max_age_days * 86400
        removed = 0
        for root, dirs, files in os.walk(self._archive_dir, topdown=False):
            for filename in files:
                filepath = Path(root) / filename
                try:
                    if filepath.stat().st_mtime < cutoff:
                        filepath.unlink()
                        removed += 1
                except OSError as e:
                    logger.warning("Failed to remove %s: %s", filepath, e)
            for dirname in dirs:
                dirpath = Path(root) / dirname
                try:
                    dirpath.rmdir()  # only succeeds if empty
                except OSError:
                    pass

        if removed:
            logger.info(
                "Archive cleanup: removed %d files older than %d days", removed, max_age_days
            )
        return removed
