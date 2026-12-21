"""Persistent content version history: {data_dir}/history/{uid}/{item_id}.json.

The history files are the single source of truth for diff detection:
first sighting -> new, content_hash change -> updated, otherwise unchanged.
Never deleted.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from src.models import Item
from src.timeutil import now_beijing

logger = logging.getLogger(__name__)


class ContentHistory:
    def __init__(self, data_dir: Path) -> None:
        self._history_dir = data_dir / "history"

    def _item_path(self, uid: str, item_id: str) -> Path:
        return self._history_dir / uid / f"{item_id}.json"

    def _load(self, uid: str, item_id: str) -> dict | None:
        path = self._item_path(uid, item_id)
        if not path.exists():
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Failed to load history %s: %s", path, e)
            return None

    def _save(self, uid: str, item_id: str, data: dict) -> None:
        path = self._item_path(uid, item_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _latest_hash(self, uid: str, item_id: str) -> str | None:
        """Latest recorded content_hash, or None if the item is unknown."""
        existing = self._load(uid, item_id)
        if existing is None:
            return None
        versions = existing.get("versions", [])
        return versions[-1].get("content_hash", "") if versions else ""

    def diff_batch(self, uid: str, items: list[Item]) -> tuple[list[Item], list[Item]]:
        """Classify items against recorded history without writing anything."""
        new_items: list[Item] = []
        updated_items: list[Item] = []
        seen: set[str] = set()
        for item in items:
            # Zhihu pages overlap (they return more than `limit`), so one batch
            # can hold the same item twice; count it once.
            if item.id in seen:
                continue
            seen.add(item.id)
            latest = self._latest_hash(uid, item.id)
            if latest is None:
                new_items.append(item)
            elif item.content_hash and item.content_hash != latest:
                updated_items.append(item)
        return new_items, updated_items

    def record(self, uid: str, item: Item) -> None:
        """Append a version for an item (create the record on first sight)."""
        now = now_beijing().isoformat()
        version = {
            "timestamp": now,
            "content_hash": item.content_hash,
            "title": item.title,
            "summary": item.summary,
        }
        existing = self._load(uid, item.id)
        if existing is None:
            self._save(uid, item.id, {
                "item_id": item.id,
                "content_type": item.content_type.value,
                "url": item.url,
                "first_seen": now,
                "versions": [version],
            })
            return
        existing.setdefault("versions", []).append(version)
        existing["url"] = item.url
        self._save(uid, item.id, existing)
        logger.info("Content updated: %s/%s (version %d)", uid, item.id, len(existing["versions"]))

    def record_batch(self, uid: str, items: list[Item]) -> tuple[list[Item], list[Item]]:
        """Diff then persist new/updated versions. Returns (new_items, updated_items)."""
        new_items, updated_items = self.diff_batch(uid, items)
        for item in new_items + updated_items:
            self.record(uid, item)
        return new_items, updated_items

    def version_count(self, uid: str, item_id: str) -> int:
        existing = self._load(uid, item_id)
        return len(existing.get("versions", [])) if existing else 0
