"""Feishu card sender via the custom-app message API (lark-oapi).

Every payload is archived to {data_dir}/sent/{date}/ before sending, as a
permanent record of exactly what was pushed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

import lark_oapi as lark
from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

from src.card import card_text, card_title
from src.timeutil import now_beijing

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = (1, 3, 9)


class SendError(Exception):
    pass


class Sender:
    def __init__(self, client: lark.Client, data_dir: Path) -> None:
        self._client = client
        self._sent_dir = data_dir / "sent"

    def _save_payload(self, card: dict, chat_ids: list[str]) -> Path:
        now = now_beijing()
        slug = re.sub(r"[^\w一-鿿-]", "_", card_title(card))[:60].strip("_") or "card"
        day_dir = self._sent_dir / now.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / f"{now.strftime('%H%M%S')}_{slug}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"chat_ids": chat_ids, "card": card}, f, ensure_ascii=False, indent=2)
        return path

    async def _create(self, chat_id: str, content: str) -> None:
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type("interactive")
                .content(content)
                .build()
            )
            .build()
        )
        # The lark SDK call is synchronous; keep it off the event loop
        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None, lambda: self._client.im.v1.message.create(request)
        )
        if not response.success():
            raise SendError(f"message create failed: code={response.code} msg={response.msg}")

    async def send(self, chat_ids: list[str], card: dict) -> int:
        """Send a card to each chat with per-chat retry.

        One chat exhausting its retries is logged as ERROR and does not block
        the others; nothing is raised (pipeline already logs context).

        Returns:
            Number of chats that received the card.
        """
        delivered = 0
        title = card_title(card)
        path = self._save_payload(card, chat_ids)
        content = json.dumps(card, ensure_ascii=False)
        logger.info("Sending card [%s] -> %d chats (saved %s)", title, len(chat_ids), path.name)
        logger.info("Card content: %s", card_text(card))

        for chat_id in chat_ids:
            last_error: Exception | None = None
            for attempt in range(1, _MAX_ATTEMPTS + 1):
                try:
                    await self._create(chat_id, content)
                    # "Card sent" wording is a contract with maintain/verify.sh
                    logger.info("Card sent [%s] -> %s", title, chat_id)
                    last_error = None
                    delivered += 1
                    break
                except Exception as e:
                    last_error = e
                    if attempt < _MAX_ATTEMPTS:
                        delay = _BACKOFF_SECONDS[attempt - 1]
                        logger.warning(
                            "Send attempt %d/%d to %s failed (%s), retrying in %ds",
                            attempt, _MAX_ATTEMPTS, chat_id, e, delay,
                        )
                        await asyncio.sleep(delay)
            if last_error is not None:
                logger.error(
                    "Send [%s] to %s failed after %d attempts: %s",
                    title, chat_id, _MAX_ATTEMPTS, last_error,
                )
        return delivered
