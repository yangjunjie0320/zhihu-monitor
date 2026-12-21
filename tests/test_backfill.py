import argparse
from datetime import datetime

import httpx
import pytest

from main import parse_since
from src import card
from src.models import ContentType
from src.timeutil import BEIJING_TZ
from src.zhihu import ZhihuClient

SINCE = 1_000_000


def _answer(i, ts):
    return {"id": i, "question": {"id": 1, "title": f"q{i}"}, "created_time": ts}


def _client(handler, activities=False):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ZhihuClient(http, "z_c0=x", include_activities=activities)


async def test_fetch_since_pages_until_older_than_cutoff():
    pages = {
        0: [_answer(i, SINCE + 100 - i) for i in range(20)],
        20: [_answer(20, SINCE + 1), _answer(21, SINCE - 1)] + [
            _answer(i, SINCE - 10) for i in range(22, 40)
        ],
        40: [_answer(i, SINCE - 100) for i in range(40, 60)],
    }
    seen_offsets = []

    def handler(request):
        if "/answers" not in request.url.path:
            return httpx.Response(200, json={"data": [], "paging": {"is_end": True}})
        offset = int(request.url.params["offset"])
        seen_offsets.append(offset)
        return httpx.Response(200, json={"data": pages[offset], "paging": {"is_end": False}})

    items, errors = await _client(handler).fetch_since("u", SINCE)
    assert errors == []
    assert seen_offsets == [0, 20, 40]  # page at 20 still had in-window entries
    assert {i.id for i in items} == {str(i) for i in range(21)}


async def test_fetch_since_follows_activity_paging_next():
    base = "https://www.zhihu.com/api/v3/moments/u/activities"

    def act(i, ts):
        return {
            "verb": "MEMBER_VOTEUP_ANSWER",
            "action_text": "赞同了回答",
            "created_time": ts,
            "target": {"id": i, "type": "answer", "question": {"id": 1, "title": "t"}},
        }

    def handler(request):
        url = str(request.url)
        if not url.startswith(base):
            return httpx.Response(200, json={"data": [], "paging": {"is_end": True}})
        if "after_id" not in url:
            return httpx.Response(200, json={
                "data": [act(1, SINCE + 5)],
                "paging": {"is_end": False, "next": base + "?after_id=1"},
            })
        return httpx.Response(200, json={
            "data": [act(2, SINCE + 1), act(3, SINCE - 1)],
            "paging": {"is_end": True},
        })

    items, errors = await _client(handler, activities=True).fetch_since("u", SINCE)
    assert errors == []
    acts = [i for i in items if i.content_type == ContentType.ACTIVITY]
    assert [i.id for i in acts] == ["member_voteup_answer_1", "member_voteup_answer_2"]


async def test_fetch_since_reports_auth_error():
    items, errors = await _client(lambda r: httpx.Response(401)).fetch_since("u", SINCE)
    assert items == []
    assert errors and all(critical for _, critical in errors)


async def test_fetch_since_refuses_foreign_paging_url():
    def handler(request):
        if "moments" in request.url.path:
            return httpx.Response(200, json={
                "data": [{"verb": "MEMBER_VOTEUP_ANSWER", "created_time": SINCE + 1,
                          "target": {"id": 1, "type": "answer"}}],
                "paging": {"is_end": False, "next": "https://evil.example/next"},
            })
        return httpx.Response(200, json={"data": [], "paging": {"is_end": True}})

    _, errors = await _client(handler, activities=True).fetch_since("u", SINCE)
    assert any("paging url" in msg for msg, _ in errors)


def test_parse_since_is_beijing_time():
    assert parse_since("2026-12-12") == datetime(2026, 12, 12, tzinfo=BEIJING_TZ)
    assert parse_since("2026-12-12 13:05") == datetime(2026, 12, 12, 13, 5, tzinfo=BEIJING_TZ)
    with pytest.raises(argparse.ArgumentTypeError):
        parse_since("12/12")


def test_backfill_card_tag():
    from tests.test_card import _item

    c = card.new_content_card([_item("a", ContentType.ANSWER)], "toyama", tag="[补发]")
    assert card.card_title(c) == "[补发] toyama 回答"
