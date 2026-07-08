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


def test_new_content_card_counts_and_grouping():
    items = [
        _item("a1", ContentType.ANSWER),
        _item("a2", ContentType.ANSWER),
        _item("p1", ContentType.PIN, has_images=True),
    ]
    c = card.new_content_card(items, "马前卒")
    assert card.card_title(c) == "[NEW] 知乎新内容 (3条) -- 马前卒"
    text = card.card_text(c, max_len=10000)
    assert "2条回答 | 1条想法" in text
    assert "[IMG]" in text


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
