"""Unified data contract: monitor targets and content items."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ContentType(StrEnum):
    ANSWER = "answer"
    PIN = "pin"
    ARTICLE = "article"
    ACTIVITY = "activity"


@dataclass(frozen=True)
class MonitorTarget:
    """A Zhihu user to monitor and the Feishu chats to notify."""

    user_id: str
    chat_ids: tuple[str, ...]
    user_name: str = ""

    @property
    def display_name(self) -> str:
        return self.user_name or self.user_id


@dataclass(frozen=True)
class Item:
    """A piece of Zhihu content. All parsers return this; raw dicts stay in zhihu.py."""

    id: str
    content_type: ContentType
    title: str
    url: str
    summary: str
    created_time: datetime
    has_images: bool = False
    content_hash: str = ""  # md5(title|updated_ts), drives diff detection
