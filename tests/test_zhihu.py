from src.models import ContentType
from src.zhihu import parse_activity, parse_answer, parse_article, parse_pin


def test_parse_answer():
    raw = {
        "id": 123,
        "question": {"id": 456, "title": "问题标题"},
        "excerpt": "<p>回答&amp;摘要</p>",
        "content": "<p>text <img src='x'></p>",
        "created_time": 1751328000,
        "updated_time": 1751328100,
    }
    item = parse_answer(raw)
    assert item.id == "123"
    assert item.content_type == ContentType.ANSWER
    assert item.title == "问题标题"
    assert item.url == "https://www.zhihu.com/question/456/answer/123"
    assert item.summary == "回答&摘要"
    assert item.has_images
    assert item.created_time.tzname() == "UTC+08:00"


def test_parse_answer_hash_tracks_updates():
    raw = {"id": 1, "question": {"id": 2, "title": "t"}, "created_time": 100}
    h1 = parse_answer(raw).content_hash
    h2 = parse_answer({**raw, "updated_time": 200}).content_hash
    assert h1 != h2


def test_parse_pin_blocks():
    raw = {
        "id": 9,
        "created": 1751328000,
        "content": [
            {"type": "text", "content": "短标题<br>第二行"},
            {"type": "image", "url": "x"},
            {"type": "hologram", "whatever": 1},  # unknown type: skipped, no crash
        ],
    }
    item = parse_pin(raw)
    assert item.content_type == ContentType.PIN
    assert item.url == "https://www.zhihu.com/pin/9"
    assert item.has_images
    assert item.summary


def test_parse_pin_content_as_json_string():
    raw = {"id": 9, "created": 0, "content": '[{"type": "text", "content": "hi"}]'}
    assert parse_pin(raw).summary == "hi"


def test_parse_pin_long_first_line_keeps_default_title():
    raw = {"id": 9, "created": 0, "content": [{"type": "text", "content": "x" * 60}]}
    assert parse_pin(raw).title == "想法"


def test_parse_activity_voteup():
    raw = {
        "verb": "MEMBER_VOTEUP_ANSWER",
        "action_text": "赞同了回答",
        "created_time": 1751328000,
        "target": {
            "type": "answer",
            "id": 111,
            "excerpt": "<p>被赞回答摘要</p>",
            "author": {"name": "某作者"},
            "question": {"id": 222, "title": "问题标题"},
        },
    }
    item = parse_activity(raw)
    assert item.content_type == ContentType.ACTIVITY
    assert item.id == "member_voteup_answer_111"
    assert item.title == "赞同了回答：问题标题"
    assert item.url == "https://www.zhihu.com/question/222/answer/111"
    assert "某作者" in item.summary and "被赞回答摘要" in item.summary


def test_parse_activity_skips_creation_verbs():
    for verb in ("MEMBER_ANSWER_QUESTION", "MEMBER_CREATE_PIN", "MEMBER_CREATE_ARTICLE"):
        assert parse_activity({"verb": verb, "target": {"id": 1}}) is None


def test_parse_activity_unknown_verb_kept():
    raw = {
        "verb": "MEMBER_FOLLOW_QUESTION",
        "action_text": "关注了问题",
        "created_time": 0,
        "target": {"type": "question", "id": 333, "title": "问题"},
    }
    item = parse_activity(raw)
    assert item.title == "关注了问题：问题"
    assert item.url == "https://www.zhihu.com/question/333"


def test_parse_article():
    raw = {
        "id": 777,
        "title": "文章标题",
        "excerpt": "摘要",
        "created": 1751328000,
    }
    item = parse_article(raw)
    assert item.content_type == ContentType.ARTICLE
    assert item.url == "https://zhuanlan.zhihu.com/p/777"
    assert not item.has_images
