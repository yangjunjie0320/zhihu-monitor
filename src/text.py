"""Text processing: HTML stripping and summary extraction."""

from __future__ import annotations

import re

_ENTITIES = {
    "&amp;": "&",
    "&lt;": "<",
    "&gt;": ">",
    "&quot;": '"',
    "&#39;": "'",
    "&nbsp;": " ",
}


def strip_html(html: str) -> str:
    """Remove HTML tags, decode common entities, collapse whitespace."""
    text = re.sub(r"<[^>]+>", "", html)
    for entity, char in _ENTITIES.items():
        text = text.replace(entity, char)
    return re.sub(r"\s+", " ", text).strip()


def extract_summary(text: str, max_len: int = 200) -> str:
    """Truncate text to max_len characters with an ellipsis."""
    text = text.strip()
    if len(text) <= max_len:
        return text
    return text[:max_len].rstrip() + "..."
