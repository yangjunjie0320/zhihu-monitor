"""Zhihu API v4 client and field mapping. Raw API dicts never leave this module."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable

import httpx

from src.models import ContentType, Item
from src.text import extract_summary, strip_html
from src.timeutil import timestamp_to_beijing

logger = logging.getLogger(__name__)

_BASE_URL = "https://www.zhihu.com/api/v4"
_AUTH_ERROR_CODES = (400, 401, 403)
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def _content_hash(title: str, updated_ts: int | float) -> str:
    return hashlib.md5(f"{title}|{updated_ts}".encode()).hexdigest()


def parse_answer(raw: dict) -> Item:
    answer_id = str(raw["id"])
    question = raw.get("question") or {}
    title = question.get("title", "无标题")
    created_ts = raw.get("created_time", 0)
    return Item(
        id=answer_id,
        content_type=ContentType.ANSWER,
        title=title,
        url=f"https://www.zhihu.com/question/{question.get('id', '')}/answer/{answer_id}",
        summary=extract_summary(strip_html(raw.get("excerpt", ""))),
        created_time=timestamp_to_beijing(created_ts),
        has_images="<img" in (raw.get("content") or ""),
        content_hash=_content_hash(title, raw.get("updated_time", created_ts)),
    )


def parse_pin(raw: dict) -> Item:
    pin_id = str(raw["id"])
    created_ts = raw.get("created", 0)

    blocks = raw.get("content", [])
    if isinstance(blocks, str):
        try:
            blocks = json.loads(blocks)
        except json.JSONDecodeError:
            blocks = []

    title = "想法"
    summary_text = ""
    has_images = False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type", "")
        if block_type == "text":
            clean = strip_html(block.get("content", ""))
            if not summary_text:
                summary_text = clean
                first_line = clean.split("\n")[0]
                if len(first_line) <= 50:
                    title = first_line
        elif block_type == "image":
            has_images = True
        elif block_type not in ("link", "video"):
            # Unknown block type: skip, not crash (Zhihu may add types)
            logger.debug("Unknown pin block type '%s' in pin %s", block_type, pin_id)

    return Item(
        id=pin_id,
        content_type=ContentType.PIN,
        title=title,
        url=f"https://www.zhihu.com/pin/{pin_id}",
        summary=extract_summary(summary_text),
        created_time=timestamp_to_beijing(created_ts),
        has_images=has_images,
        content_hash=_content_hash(title, raw.get("updated", created_ts)),
    )


def parse_article(raw: dict) -> Item:
    article_id = str(raw["id"])
    title = raw.get("title", "无标题")
    created_ts = raw.get("created", 0)
    return Item(
        id=article_id,
        content_type=ContentType.ARTICLE,
        title=title,
        url=f"https://zhuanlan.zhihu.com/p/{article_id}",
        summary=extract_summary(strip_html(raw.get("excerpt", ""))),
        created_time=timestamp_to_beijing(created_ts),
        has_images="<img" in (raw.get("content") or ""),
        content_hash=_content_hash(title, raw.get("updated", created_ts)),
    )


class _Endpoint:
    def __init__(self, path: str, include: str, parse: Callable[[dict], Item], sorted_: bool):
        self.path = path
        self.include = include
        self.parse = parse
        self.sorted = sorted_


_ENDPOINTS = {
    "answers": _Endpoint(
        "answers",
        "data[*].content,excerpt,created_time,updated_time,"
        "voteup_count,comment_count,question.title",
        parse_answer,
        sorted_=True,
    ),
    "pins": _Endpoint(
        "pins",
        "data[*].content,created,updated,comment_count,reaction_count",
        parse_pin,
        sorted_=False,
    ),
    "articles": _Endpoint(
        "articles",
        "data[*].content,excerpt,created,updated,voteup_count,comment_count,image_url,title",
        parse_article,
        sorted_=True,
    ),
}

# (message, is_critical): critical means sustained auth failure -> cookie card
FetchErrors = list[tuple[str, bool]]


class ZhihuClient:
    """Async client for the three per-user content endpoints."""

    def __init__(self, http: httpx.AsyncClient, cookie_header: str, limit: int = 5) -> None:
        self._http = http
        self._cookie_header = cookie_header
        self._limit = limit

    def _headers(self, uid: str) -> dict[str, str]:
        return {
            "User-Agent": _USER_AGENT,
            "Referer": f"https://www.zhihu.com/people/{uid}",
            "x-requested-with": "fetch",
            "Cookie": self._cookie_header,
        }

    async def _fetch_kind(self, uid: str, kind: str) -> list[Item]:
        ep = _ENDPOINTS[kind]
        params = {"include": ep.include, "limit": str(self._limit), "offset": "0"}
        if ep.sorted:
            params["sort_by"] = "created"

        resp = await self._http.get(
            f"{_BASE_URL}/members/{uid}/{ep.path}",
            params=params,
            headers=self._headers(uid),
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        items: list[Item] = []
        for raw in data.get("data", []):
            try:
                items.append(ep.parse(raw))
            except (KeyError, TypeError, ValueError) as e:
                # API response shape changed: log with raw snippet, skip the entry
                snippet = json.dumps(raw, ensure_ascii=False)[:200]
                logger.error("Failed to parse %s for %s: %s -- raw: %s", kind, uid, e, snippet)
        logger.info("Fetched %d %s for %s", len(items), kind, uid)
        return items

    async def fetch_all(self, uid: str) -> tuple[list[Item], FetchErrors]:
        """Fetch answers, pins, and articles; one kind failing does not block the rest.

        Returns:
            (items, errors) where errors are (message, is_critical) tuples.
        """
        items: list[Item] = []
        errors: FetchErrors = []
        for kind in _ENDPOINTS:
            try:
                items.extend(await self._fetch_kind(uid, kind))
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if code in _AUTH_ERROR_CODES:
                    msg = f"Cookie 已失效 ({code})，请更新 Cookie 文件"
                    errors.append((msg, True))
                else:
                    errors.append((f"{kind} API error for {uid}: HTTP {code}", False))
                logger.warning("HTTP %d fetching %s for %s", code, kind, uid)
            except httpx.HTTPError as e:
                errors.append((f"{kind} network error for {uid}: {e}", False))
                logger.warning("Network error fetching %s for %s: %s", kind, uid, e)
            except ValueError as e:
                errors.append((f"{kind} bad response for {uid}: {e}", False))
                logger.warning("Bad response fetching %s for %s: %s", kind, uid, e)
        return items, errors
