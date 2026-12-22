"""Zhihu API v4 / v3 moments client and field mapping. Raw API dicts never leave this module."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable

import httpx

from src.models import ContentType, Item
from src.text import extract_summary, strip_html
from src.timeutil import timestamp_to_beijing

logger = logging.getLogger(__name__)

_BASE_URL = "https://www.zhihu.com/api/v4"
_MOMENTS_URL = "https://www.zhihu.com/api/v3/moments"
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


def _moment_target_url(target: dict) -> str:
    ttype = target.get("type", "")
    tid = target.get("id", "")
    if ttype == "answer":
        qid = (target.get("question") or {}).get("id", "")
        return f"https://www.zhihu.com/question/{qid}/answer/{tid}"
    if ttype == "article":
        return f"https://zhuanlan.zhihu.com/p/{tid}"
    if ttype == "pin":
        return f"https://www.zhihu.com/pin/{tid}"
    if ttype == "question":
        return f"https://www.zhihu.com/question/{tid}"
    return str(target.get("url", ""))


def parse_activity(raw: dict) -> Item | None:
    """Map a v3 moments feed entry to an Item.

    Returns None for creation verbs (answer/pin/article creation is already
    covered by the per-kind endpoints; pushing them here would double-notify).
    Unknown non-creation verbs are kept, labeled by their action_text.
    """
    verb = raw.get("verb", "")
    if verb == "MEMBER_ANSWER_QUESTION" or verb.startswith("MEMBER_CREATE_"):
        return None

    target = raw.get("target") or {}
    target_id = str(target["id"])
    action = raw.get("action_text") or verb or "动态"
    title = (
        target.get("title")
        or (target.get("question") or {}).get("title")
        or extract_summary(strip_html(target.get("excerpt", "")))
        or "无标题"
    )
    author = (target.get("author") or {}).get("name", "")
    summary = extract_summary(strip_html(target.get("excerpt", "")))
    if author:
        summary = f"作者：{author}" + (f"\n{summary}" if summary else "")
    created_ts = raw.get("created_time", 0)
    return Item(
        id=f"{verb.lower()}_{target_id}",
        content_type=ContentType.ACTIVITY,
        title=f"{action}：{title}",
        url=_moment_target_url(target),
        summary=summary,
        created_time=timestamp_to_beijing(created_ts),
        has_images=False,
        content_hash=_content_hash(title, created_ts),
    )


class _Endpoint:
    def __init__(
        self,
        path: str,
        include: str,
        parse: Callable[[dict], Item],
        sorted_: bool,
        ts_key: str,
    ):
        self.path = path
        self.include = include
        self.parse = parse
        self.sorted = sorted_
        self.ts_key = ts_key  # raw field holding the creation unix time


_ENDPOINTS = {
    "answers": _Endpoint(
        "answers",
        "data[*].content,excerpt,created_time,updated_time,"
        "voteup_count,comment_count,question.title",
        parse_answer,
        sorted_=True,
        ts_key="created_time",
    ),
    "pins": _Endpoint(
        "pins",
        "data[*].content,created,updated,comment_count,reaction_count",
        parse_pin,
        sorted_=False,
        ts_key="created",
    ),
    "articles": _Endpoint(
        "articles",
        "data[*].content,excerpt,created,updated,voteup_count,comment_count,image_url,title",
        parse_article,
        sorted_=True,
        ts_key="created",
    ),
}

# (message, is_critical): critical means sustained auth failure -> cookie card
FetchErrors = list[tuple[str, bool]]

_BACKFILL_PAGE_SIZE = 20
_BACKFILL_MAX_PAGES = 30


class _Page:
    """One parsed API page plus what paging needs from the raw response."""

    def __init__(self, items: list[Item], raw_ts: list[int], is_end: bool, next_url: str):
        self.items = items
        self.raw_ts = raw_ts  # creation times of every raw entry, parsed or skipped
        self.is_end = is_end
        self.next_url = next_url


class ZhihuClient:
    """Async client for the per-user content endpoints (v4) and activities (v3 moments)."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        cookie_header: str,
        limit: int = 5,
        include_activities: bool = False,
    ) -> None:
        self._http = http
        self._cookie_header = cookie_header
        self._limit = limit
        self._include_activities = include_activities

    def _headers(self, uid: str) -> dict[str, str]:
        return {
            "User-Agent": _USER_AGENT,
            "Referer": f"https://www.zhihu.com/people/{uid}",
            "x-requested-with": "fetch",
            "Cookie": self._cookie_header,
        }

    def _parse_page(self, uid: str, kind: str, data: dict) -> _Page:
        if kind == "activities":
            parse: Callable[[dict], Item | None] = parse_activity
            ts_key = "created_time"
        else:
            parse = _ENDPOINTS[kind].parse
            ts_key = _ENDPOINTS[kind].ts_key

        items: list[Item] = []
        raw_ts: list[int] = []
        for raw in data.get("data", []):
            ts = raw.get(ts_key) if isinstance(raw, dict) else None
            if isinstance(ts, int | float):
                raw_ts.append(int(ts))
            try:
                item = parse(raw)
            except (KeyError, TypeError, ValueError) as e:
                # API response shape changed: log with raw snippet, skip the entry
                snippet = json.dumps(raw, ensure_ascii=False)[:200]
                logger.error("Failed to parse %s for %s: %s -- raw: %s", kind, uid, e, snippet)
                continue
            if item is not None:
                items.append(item)

        paging = data.get("paging") or {}
        return _Page(
            items,
            raw_ts,
            is_end=bool(paging.get("is_end", True)),
            next_url=str(paging.get("next") or ""),
        )

    async def _get_json(self, uid: str, url: str, params: dict | None = None) -> dict:
        resp = await self._http.get(url, params=params, headers=self._headers(uid), timeout=30)
        resp.raise_for_status()
        return resp.json()

    async def _fetch_kind_page(self, uid: str, kind: str, limit: int, offset: int) -> _Page:
        ep = _ENDPOINTS[kind]
        params = {"include": ep.include, "limit": str(limit), "offset": str(offset)}
        if ep.sorted:
            params["sort_by"] = "created"
        data = await self._get_json(uid, f"{_BASE_URL}/members/{uid}/{ep.path}", params)
        return self._parse_page(uid, kind, data)

    async def _fetch_kind(self, uid: str, kind: str) -> list[Item]:
        page = await self._fetch_kind_page(uid, kind, self._limit, 0)
        logger.info("Fetched %d %s for %s", len(page.items), kind, uid)
        return page.items

    async def _fetch_activities_page(self, uid: str, next_url: str = "") -> _Page:
        if next_url:
            # paging.next is an absolute URL; only follow it on zhihu's own host
            if not next_url.startswith(_MOMENTS_URL + "/"):
                raise ValueError(f"unexpected activities paging url: {next_url[:120]}")
            data = await self._get_json(uid, next_url)
        else:
            data = await self._get_json(
                uid, f"{_MOMENTS_URL}/{uid}/activities", {"limit": "10", "desktop": "true"}
            )
        return self._parse_page(uid, "activities", data)

    async def _fetch_activities(self, uid: str) -> list[Item]:
        page = await self._fetch_activities_page(uid)
        logger.info("Fetched %d activities for %s", len(page.items), uid)
        return page.items

    async def _fetch_kind_since(self, uid: str, kind: str, since_ts: int) -> list[Item]:
        """Page back through one kind until entries are older than since_ts."""
        items: list[Item] = []
        next_url = ""
        for page_no in range(_BACKFILL_MAX_PAGES):
            if kind == "activities":
                page = await self._fetch_activities_page(uid, next_url)
            else:
                page = await self._fetch_kind_page(
                    uid, kind, _BACKFILL_PAGE_SIZE, page_no * _BACKFILL_PAGE_SIZE
                )
            items.extend(i for i in page.items if i.created_time.timestamp() >= since_ts)
            # Stop once a whole page is older than the cutoff. Judging by the whole
            # page, not the last entry, tolerates pinned items and unsorted pins.
            if not page.raw_ts or max(page.raw_ts) < since_ts or page.is_end:
                break
            if kind == "activities":
                next_url = page.next_url
                if not next_url:
                    break
        else:
            logger.warning(
                "Backfill %s for %s hit the %d-page cap; older entries not fetched",
                kind, uid, _BACKFILL_MAX_PAGES,
            )
        logger.info("Backfill fetched %d %s for %s since cutoff", len(items), kind, uid)
        return items

    def _kinds(self) -> list[str]:
        kinds = list(_ENDPOINTS)
        if self._include_activities:
            kinds.append("activities")
        return kinds

    @property
    def kind_count(self) -> int:
        """Requests attempted per user and round; each failed kind yields one error."""
        return len(self._kinds())

    async def fetch_all(self, uid: str) -> tuple[list[Item], FetchErrors]:
        """Fetch answers, pins, articles, and (optionally) activities;
        one kind failing does not block the rest.

        Returns:
            (items, errors) where errors are (message, is_critical) tuples.
        """

        async def fetch(kind: str) -> list[Item]:
            if kind == "activities":
                return await self._fetch_activities(uid)
            return await self._fetch_kind(uid, kind)

        return await self._collect(uid, fetch)

    async def fetch_since(self, uid: str, since_ts: int) -> tuple[list[Item], FetchErrors]:
        """Backfill: every kind created at or after since_ts (unix seconds), paged."""

        async def fetch(kind: str) -> list[Item]:
            return await self._fetch_kind_since(uid, kind, since_ts)

        return await self._collect(uid, fetch)

    async def _collect(
        self, uid: str, fetch: Callable[[str], Awaitable[list[Item]]]
    ) -> tuple[list[Item], FetchErrors]:
        items: list[Item] = []
        errors: FetchErrors = []
        for kind in self._kinds():
            try:
                items.extend(await fetch(kind))
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if code in _AUTH_ERROR_CODES:
                    msg = f"Cookie 已失效 ({code})，请更新 Cookie 文件"
                    errors.append((msg, True))
                else:
                    errors.append((f"{kind} API error for {uid}: HTTP {code}", False))
                logger.warning("HTTP %d fetching %s for %s", code, kind, uid)
            except httpx.HTTPError as e:
                # httpx timeouts stringify to "": the type name is the only clue
                detail = f"{type(e).__name__}: {e}"
                errors.append((f"{kind} network error for {uid}: {detail}", False))
                logger.warning("Network error fetching %s for %s: %s", kind, uid, detail)
            except ValueError as e:
                errors.append((f"{kind} bad response for {uid}: {e}", False))
                logger.warning("Bad response fetching %s for %s: %s", kind, uid, e)
        return items, errors
