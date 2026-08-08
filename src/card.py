"""Feishu interactive card builders. Pure functions: data in, card dict out. No emoji."""

from __future__ import annotations

from src.models import ContentType, Item

_TYPE_LABELS = {
    ContentType.ANSWER: "回答",
    ContentType.PIN: "想法",
    ContentType.ARTICLE: "文章",
    ContentType.ACTIVITY: "动态",
}
_TYPE_ORDER = [ContentType.ANSWER, ContentType.PIN, ContentType.ARTICLE, ContentType.ACTIVITY]


def _label(ct: ContentType) -> str:
    return _TYPE_LABELS.get(ct, "内容")


def _card(title: str, template: str, elements: list[dict]) -> dict:
    # Inner card object only: im.v1 message.create takes it as the JSON content
    return {
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "elements": elements,
    }


def _summary_line(items: list[Item]) -> list[dict]:
    grouped: dict[ContentType, list[Item]] = {}
    for item in items:
        grouped.setdefault(item.content_type, []).append(item)
    parts = [f"{len(grouped[ct])}条{_label(ct)}" for ct in _TYPE_ORDER if ct in grouped]
    if not parts:
        return []
    return [{"tag": "markdown", "content": " | ".join(parts)}, {"tag": "hr"}]


def new_content_card(items: list[Item], user_name: str = "") -> dict:
    """Header + per-type counts, then items grouped by type."""
    elements = _summary_line(items)

    grouped: dict[ContentType, list[Item]] = {}
    for item in items:
        grouped.setdefault(item.content_type, []).append(item)

    for ct in _TYPE_ORDER:
        for item in grouped.get(ct, []):
            time_str = item.created_time.strftime("%m-%d %H:%M")
            image_tag = " [IMG]" if item.has_images else ""
            elements.append({
                "tag": "markdown",
                "content": (
                    f"**[{_label(ct)}]** [{item.title}]({item.url}){image_tag}\n"
                    f"{item.summary}\n"
                    f"{time_str}"
                ),
            })
        if grouped.get(ct):
            elements.append({"tag": "hr"})
    if elements and elements[-1].get("tag") == "hr":
        elements.pop()

    name_suffix = f" -- {user_name}" if user_name else ""
    return _card(f"[NEW] 知乎新内容 ({len(items)}条){name_suffix}", "blue", elements)


def heartbeat_card(display_name: str, silence_hours: int) -> dict:
    return _card(
        "[OK] 监控服务正常运行",
        "green",
        [{
            "tag": "markdown",
            "content": (
                f"用户 **{display_name}** 的监控服务运行正常。\n"
                f"过去 {silence_hours} 小时内未检测到新内容或变更。"
            ),
        }],
    )


def error_card(uid: str, errors: list[str]) -> dict:
    error_text = "\n".join(f"- {e}" for e in errors[-10:])
    return _card(
        "[ERROR] 监控错误报告",
        "red",
        [{"tag": "markdown", "content": f"用户 **{uid}** 出现以下错误:\n\n{error_text}"}],
    )


def cookie_card(days_left: int) -> dict:
    if days_left <= 0:
        return _card(
            "[COOKIE] Cookie 已过期",
            "red",
            [{
                "tag": "markdown",
                "content": (
                    "知乎 Cookie 已过期，监控可能无法正常获取数据。\n请立即更新 Cookie 文件。"
                ),
            }],
        )
    return _card(
        "[COOKIE] Cookie 即将过期",
        "orange",
        [{
            "tag": "markdown",
            "content": (
                f"知乎 Cookie 将在 **{days_left}天** 内过期。\n"
                f"请及时更新 Cookie 文件以避免监控中断。"
            ),
        }],
    )


def debug_card(uid: str, info: dict) -> dict:
    info_lines = "\n".join(f"- **{k}**: {v}" for k, v in info.items())
    return _card(
        "[DEBUG] 调试信息",
        "grey",
        [{"tag": "markdown", "content": f"用户: **{uid}**\n\n{info_lines}"}],
    )


def card_title(card: dict) -> str:
    return card.get("header", {}).get("title", {}).get("content", "")


def card_text(card: dict, max_len: int = 300) -> str:
    """Flatten markdown elements for logging / dry-run output."""
    parts = [
        el.get("content", "")
        for el in card.get("elements", [])
        if el.get("tag") == "markdown"
    ]
    return " | ".join(parts)[:max_len]
