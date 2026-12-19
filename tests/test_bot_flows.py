import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import EditMessageText

from bench.config import Settings
from bot.main import build_dispatcher
from bot.progress import ProgressReporter
from bot.state import SessionStore, State


def _make_settings() -> Settings:
    return Settings(
        api_id=123,
        api_hash="hash",
        bot_token="123:ABC",
        admin_id=777,
        allowed_users=frozenset({777}),
        bench_chat_id=777,
    )


class BotFlowsTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_reporter_honors_retry_after_even_with_force(self):
        method = EditMessageText(chat_id=1, message_id=2, text="x")
        bot = SimpleNamespace(
            edit_message_text=AsyncMock(
                side_effect=[TelegramRetryAfter(method=method, message="flood", retry_after=5), True]
            )
        )
        reporter = ProgressReporter(bot, chat_id=1, message_id=2, interval_sec=2.0)

        ok1 = await reporter.update("first", force=True)
        self.assertFalse(ok1)
        # Active cooldown must suppress even force=True when wait_if_flood=False
        ok2 = await reporter.update("second", force=True, wait_if_flood=False)
        self.assertFalse(ok2)
        self.assertEqual(bot.edit_message_text.await_count, 1)

    async def test_progress_reporter_close_blocks_late_edits(self):
        bot = SimpleNamespace(edit_message_text=AsyncMock(return_value=True))
        reporter = ProgressReporter(bot, chat_id=1, message_id=2, interval_sec=2.0)
        self.assertTrue(await reporter.update("Final summary", force=True, close_after=True))
        self.assertTrue(reporter.closed)
        self.assertFalse(await reporter.update("Stale progress", force=True))
        self.assertEqual(bot.edit_message_text.await_count, 1)

    async def test_progress_reporter_serializes_concurrent_calls(self):
        calls = 0

        async def slow_edit(**kwargs):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.05)

        bot = SimpleNamespace(edit_message_text=AsyncMock(side_effect=slow_edit))
        reporter = ProgressReporter(bot, chat_id=1, message_id=2, interval_sec=10.0)
        await asyncio.gather(
            reporter.update("msg A"),
            reporter.update("msg B"),
            reporter.update("msg C"),
        )
        self.assertEqual(calls, 1)

    async def test_menu_callback_checks_cb_from_user_not_bot_message_author(self):
        settings = _make_settings()
        store = SessionStore()
        dp = build_dispatcher(settings, store)

        # Find the registered `menu:` callback handler directly
        menu_handler = next(
            h.callback for h in dp.sub_routers[0].callback_query.handlers if h.callback.__name__ == "cb_menu"
        )
        fake_msg = SimpleNamespace(
            from_user=SimpleNamespace(id=999999),  # bot's own ID (NOT allowed!)
            edit_text=AsyncMock(),
            answer=AsyncMock(),
            chat=SimpleNamespace(id=777),
        )
        fake_cb = SimpleNamespace(
            data="menu:bench",
            from_user=SimpleNamespace(id=777),  # admin user clicking button!
            message=fake_msg,
            answer=AsyncMock(),
        )
        await menu_handler(fake_cb, SimpleNamespace())
        fake_cb.answer.assert_awaited_once()
        fake_msg.edit_text.assert_awaited_once()
        self.assertEqual(store.get(777).state, State.CONFIG_MTPROTO)

    async def test_stale_start_button_when_idle_rejected_cleanly(self):
        settings = _make_settings()
        store = SessionStore()
        dp = build_dispatcher(settings, store)
        mtp_handler = next(
            h.callback for h in dp.sub_routers[0].callback_query.handlers if h.callback.__name__ == "cb_mtproto_action"
        )
        fake_cb = SimpleNamespace(
            data="mtp:start",
            from_user=SimpleNamespace(id=777),
            message=SimpleNamespace(chat=SimpleNamespace(id=777)),
            answer=AsyncMock(),
        )
        await mtp_handler(fake_cb, SimpleNamespace())
        fake_cb.answer.assert_awaited_once()
        self.assertIn("Select at least 1 worker", fake_cb.answer.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
