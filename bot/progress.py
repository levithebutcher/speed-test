"""
bot/progress.py — Lock-guarded, FloodWait-safe Telegram message editor.

Fixes every race condition found in the old ProgressReporter:
  - asyncio.Lock serializes edits so concurrent callbacks never double-fire
  - Active TelegramRetryAfter cooldown is honored even when force=True
  - Closing the reporter prevents late tasks from overwriting final summaries
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter


class ProgressReporter:
    def __init__(
        self,
        bot: Any,
        chat_id: int,
        message_id: int,
        *,
        interval_sec: float = 4.0,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.message_id = message_id
        self.interval_sec = max(2.0, float(interval_sec))
        self._lock = asyncio.Lock()
        self._last_edit_at = 0.0
        self._cooldown_until = 0.0
        self._last_text: Optional[str] = None
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    async def update(
        self,
        text: str,
        *,
        reply_markup: Any = None,
        force: bool = False,
        wait_if_flood: bool = False,
        close_after: bool = False,
        parse_mode: Optional[str] = "HTML",
    ) -> bool:
        async with self._lock:
            if self._closed and not close_after:
                return False
            if text == self._last_text and reply_markup is None:
                if close_after:
                    self._closed = True
                return False

            now = time.monotonic()
            if now < self._cooldown_until:
                if not wait_if_flood:
                    return False
                await asyncio.sleep(self._cooldown_until - now)
                now = time.monotonic()

            if not force and (now - self._last_edit_at) < self.interval_sec:
                return False

            try:
                await self.bot.edit_message_text(
                    chat_id=self.chat_id,
                    message_id=self.message_id,
                    text=text,
                    reply_markup=reply_markup,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                self._last_edit_at = time.monotonic()
                self._last_text = text
                if close_after:
                    self._closed = True
                return True
            except TelegramRetryAfter as exc:
                retry_after = float(getattr(exc, "retry_after", 5) or 5)
                self._cooldown_until = time.monotonic() + retry_after
                if wait_if_flood:
                    await asyncio.sleep(retry_after + 0.5)
                    try:
                        await self.bot.edit_message_text(
                            chat_id=self.chat_id,
                            message_id=self.message_id,
                            text=text,
                            reply_markup=reply_markup,
                            parse_mode=parse_mode,
                            disable_web_page_preview=True,
                        )
                        self._last_edit_at = time.monotonic()
                        self._last_text = text
                        if close_after:
                            self._closed = True
                        return True
                    except Exception:
                        pass
                if close_after:
                    self._closed = True
                return False
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    self._last_edit_at = time.monotonic()
                    self._last_text = text
                    if close_after:
                        self._closed = True
                    return False
                if close_after:
                    self._closed = True
                return False
            except Exception:
                if close_after:
                    self._closed = True
                return False
