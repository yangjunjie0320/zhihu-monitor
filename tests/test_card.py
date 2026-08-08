import json
import re
from datetime import datetime

from src import card
from src.models import ContentType, Item


def _item(item_id, ct, has_images=False):
    return Item(
        id=item_id,
        content_type=ct,
        title=f"标题{item_id}",
        url=f"https://example.com/{item_id}",
        summary="摘要",
        created_time=datetime(2026, 7, 1, 12, 0),
        has_images=has_images,
    )


def test_new_content_card_mixed_types_keeps_counts_and_labels():
    items = [
        _item("a1", ContentType.ANSWER),
        _item("a2", ContentType.ANSWER),
        _item("p1", ContentType.PIN, has_images=True),
    ]
    c = card.new_content_card(items, "马前卒")
    assert card.card_title(c) == "[NEW] 马前卒 新内容 (3条)"
    text = card.card_text(c, max_len=10000)
    assert "2条回答 | 1条想法" in text
    assert "**[回答]**" in text
    assert "[IMG]" in text


def test_new_content_card_single_type_title_covers_type():
    c = card.new_content_card([_item("a1", ContentType.ANSWER)], "toyama")
    assert card.card_title(c) == "[NEW] toyama 回答"
    text = card.card_text(c, max_len=10000)
    # 标题已说明类型：无统计行、无类型前缀
    assert "条回答" not in text
    assert "**[回答]**" not in text


def test_new_content_card_single_type_multiple_items_counts_in_title():
    items = [_item("a1", ContentType.ANSWER), _item("a2", ContentType.ANSWER)]
    assert card.card_title(card.new_content_card(items, "toyama")) == "[NEW] toyama 回答 (2条)"


def test_new_content_card_generic_pin_title_not_rendered():
    item = Item(
        id="p1",
        content_type=ContentType.PIN,
        title="想法",
        url="https://example.com/p1",
        summary="想法正文",
        created_time=datetime(2026, 7, 1, 12, 0),
    )
    c = card.new_content_card([item], "toyama")
    assert card.card_title(c) == "[NEW] toyama 想法"
    text = card.card_text(c, max_len=10000)
    assert "[想法]" not in text
    assert "想法正文" in text
    assert "[07-01 12:00](https://example.com/p1)" in text


def test_new_content_card_summary_drops_title_prefix():
    item = Item(
        id="p1",
        content_type=ContentType.PIN,
        title="首行标题",
        url="https://example.com/p1",
        summary="首行标题\n第二行内容",
        created_time=datetime(2026, 7, 1, 12, 0),
    )
    text = card.card_text(card.new_content_card([item], "toyama"), max_len=10000)
    assert text.count("首行标题") == 1
    assert "第二行内容" in text


def test_cards_contain_no_emoji():
    cards = [
        card.new_content_card([_item("1", ContentType.ARTICLE)], "u"),
        card.heartbeat_card("u", 72),
        card.error_card("u", ["boom"]),
        card.cookie_card(3),
        card.cookie_card(0),
        card.debug_card("u", {"k": "v"}),
    ]
    emoji = re.compile(r"[\U0001F000-\U0001FAFF☀-➿]")
    for c in cards:
        assert not emoji.search(json.dumps(c, ensure_ascii=False))


def test_cookie_card_severity():
    assert "已过期" in card.card_title(card.cookie_card(0))
    assert "即将过期" in card.card_title(card.cookie_card(5))


def test_error_card_keeps_last_10():
    c = card.error_card("u", [f"e{i}" for i in range(15)])
    text = card.card_text(c, max_len=10000)
    assert "e14" in text and "e4" not in text
