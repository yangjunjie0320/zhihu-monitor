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


# 解析器的占位标题（无实际标题时不渲染标题行，避免「[想法] 想法」式重复）
_GENERIC_TITLES = ("想法", "无标题")


def _item_element(item: Item, single_type: bool) -> dict:
    time_str = item.created_time.strftime("%m-%d %H:%M")
    image_tag = " [IMG]" if item.has_images else ""

    if item.title in _GENERIC_TITLES:
        # 占位标题：直接摘要，时间文字兼作原文链接
        body = f"{item.summary}{image_tag}\n[{time_str}]({item.url})"
        return {"tag": "markdown", "content": body}

    # 摘要以标题开头（想法取首行作标题）时去掉重复前缀
    summary = item.summary
    if summary.startswith(item.title):
        summary = summary[len(item.title):].lstrip("\n ")
    # 单一类型时卡片标题已说明类型，省略前缀
    label_prefix = "" if single_type else f"**[{_label(item.content_type)}]** "
    lines = [f"{label_prefix}[{item.title}]({item.url}){image_tag}"]
    if summary:
        lines.append(summary)
    lines.append(time_str)
    return {"tag": "markdown", "content": "\n".join(lines)}


def new_content_card(items: list[Item], user_name: str = "", tag: str = "[NEW]") -> dict:
    """Title `{tag} {user} {type}`; body repeats no type info the title covers.

    tag is `[NEW]` for live rounds and `[补发]` for --backfill-since.
    """
    grouped: dict[ContentType, list[Item]] = {}
    for item in items:
        grouped.setdefault(item.content_type, []).append(item)
    single_type = len(grouped) == 1

    # 混合类型才需要统计行，单一类型标题已说明
    elements = [] if single_type else _summary_line(items)

    for ct in _TYPE_ORDER:
        for item in grouped.get(ct, []):
            elements.append(_item_element(item, single_type))
        if grouped.get(ct):
            elements.append({"tag": "hr"})
    if elements and elements[-1].get("tag") == "hr":
        elements.pop()

    who = user_name or "知乎"
    kind = _label(next(iter(grouped))) if single_type else "新内容"
    count_suffix = f" ({len(items)}条)" if len(items) > 1 else ""
    return _card(f"{tag} {who} {kind}{count_suffix}", "blue", elements)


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


def outage_card(rounds: int, detail: str) -> dict:
    return _card(
        "[ERROR] 知乎抓取中断",
        "red",
        [{
            "tag": "markdown",
            "content": (
                f"已连续 **{rounds}** 轮所有请求都失败，期间的新内容不会推送。\n"
                f"最近的错误：{detail}\n"
                "请检查部署机的网络和服务日志；恢复后可用 --backfill-since 补抓。"
            ),
        }],
    )


_REFRESH_HINTS = {
    "keychain_timeout": (
        "部署机屏幕上有钥匙串授权弹窗没人处理。请输入登录密码并点「始终允许」。"
    ),
    "keychain_denied": "钥匙串拒绝访问。请在部署机上重新授权，并点「始终允许」。",
    "not_logged_in": "部署机的 Chrome 没有登录知乎。请在那台 Chrome 里重新登录一次。",
    "no_chrome": "部署机上找不到 Chrome 的 Cookie 数据库。请打开 Chrome 并登录知乎。",
}


def refresh_failed_card(count: int, reason: str, detail: str) -> dict:
    hint = _REFRESH_HINTS.get(reason, f"原因：{detail}")
    return _card(
        "[COOKIE] Cookie 自动刷新失败",
        "orange",
        [{
            "tag": "markdown",
            "content": (
                f"已连续 **{count}** 次无法从 Chrome 刷新知乎 Cookie。\n{hint}\n"
                "监控会继续使用现有 Cookie，等它失效后将无法抓取。"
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
