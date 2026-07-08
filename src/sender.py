"""Feishu webhook sender: archive payload to data/sent/, then POST with retry."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

import httpx

from src.card import card_text, card_title
from src.timeutil import now_beijing

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 3
_BACKOFF_SECONDS = (1, 3, 9)


class Sender:
    """Sends card payloads to Feishu bot webhooks.

    Every payload is written to {data_dir}/sent/{date}/ before sending, as a
    permanent record of exactly what was pushed.
    """

    def __init__(self, http: httpx.AsyncClient, data_dir: Path) -> None:
        self._http = http
        self._sent_dir = data_dir / "sent"

    def _save_payload(self, payload: dict) -> Path:
        now = now_beijing()
        slug = re.sub(r"[^\w一-鿿-]", "_", card_title(payload))[:60].strip("_") or "card"
        day_dir = self._sent_dir / now.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / f"{now.strftime('%H%M%S')}_{slug}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path

    async def send(self, webhook_url: str, payload: dict) -> None:
        """Save then POST with exponential backoff.

        Raises:
            RuntimeError: If all attempts fail or Feishu rejects the payload.
        """
        title = card_title(payload)
        path = self._save_payload(payload)
        logger.info("Sending webhook [%s] -> ...%s (saved %s)", title, webhook_url[-20:], path.name)
        logger.info("Webhook content: %s", card_text(payload))

        last_error: Exception | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                resp = await self._http.post(webhook_url, json=payload, timeout=15)
                resp.raise_for_status()
                body = resp.json()
                # Feishu bot webhooks return HTTP 200 with a non-zero code on failure
                if body.get("code", 0) != 0:
                    raise RuntimeError(f"Feishu rejected webhook: {json.dumps(body)[:200]}")
                logger.info("Webhook sent [%s]", title)
                return
            except (httpx.HTTPError, RuntimeError, ValueError) as e:
                last_error = e
                if attempt < _MAX_ATTEMPTS:
                    delay = _BACKOFF_SECONDS[attempt - 1]
                    logger.warning(
                        "Webhook attempt %d/%d failed (%s), retrying in %ds",
                        attempt, _MAX_ATTEMPTS, e, delay,
                    )
                    await asyncio.sleep(delay)

        logger.error("Webhook failed after %d attempts: %s", _MAX_ATTEMPTS, last_error)
        raise RuntimeError(f"webhook send failed: {title}") from last_error
