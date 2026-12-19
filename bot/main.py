"""
bot/main.py — aiogram 3 Control Bot for Telegram Speed & Stability Bench.

Uses Cloud Bot API strictly for lightweight control UI & JSON/CSV delivery, so it
has zero namespace collision with MTProto benchmark workers (Kurigram, wzgram,
pyrogrammod, Hydrogram, Telethon, miniproto).

Run: python -m bot.main
"""

from __future__ import annotations

import asyncio
import html
import logging
import sys
from pathlib import Path
from typing import Any, Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import CallbackQuery, FSInputFile, Message

from bench.config import ConfigError, Settings, load_settings
from bench.http_bench import ALL_DIRECT_ENGINES, ALL_HLS_ENGINES, is_hls_url, run_http_suite
from bench.metrics import format_bar, format_size
from bench.mtproto_runner import run_mtproto_suite
from bench.sysinfo import collect_sysinfo, format_sysinfo
from bench.workers_spec import DEFAULT_WORKER_ORDER, WORKER_SPECS
from bot.keyboards import (
    http_conn_kb,
    http_urls_kb,
    main_menu_kb,
    mtproto_config_kb,
    results_kb,
    running_kb,
)
from bot.progress import ProgressReporter
from bot.state import SessionStore, State, UserSession

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("tg-bench-bot")


def _esc(value: Any) -> str:
    return html.escape(str(value or ""))


def _mtproto_wizard_text(session: UserSession) -> str:
    chosen = ", ".join(session.selected_workers) if session.selected_workers else "none"
    link_line = f"Source: <code>{_esc(session.message_link)}</code>\n" if session.message_link else f"Seed size: <b>{session.size_mb} MiB</b> (upload + download)\n"
    return (
        "🚀 <b>MTProto Library Benchmark</b>\n\n"
        f"Workers ({len(session.selected_workers)}): <code>{_esc(chosen)}</code>\n"
        f"{link_line}"
        f"Rounds: <b>{session.rounds}x</b>\n\n"
        "<i>Every library runs in its own isolated venv for fair disk-to-disk speed & stability numbers.</i>"
    )


def _format_mtproto_summary(report: dict[str, Any]) -> str:
    egress = (report.get("sysinfo") or {}).get("egress") or {}
    loc = ", ".join(p for p in (egress.get("city"), egress.get("country")) if p) or "unknown"
    mode_desc = f"t.me link" if report.get("mode") == "message_link" else f"{report.get('size_mb')} MiB seed"
    table = _esc(report.get("table", ""))
    lines = [
        f"✅ <b>MTProto Bench Done</b> ({_esc(mode_desc)}, {report.get('rounds', 1)}x)",
        f"📍 VM: <code>{_esc(loc)}</code> | Run: <code>{_esc(report.get('run_id'))}</code>",
        f"<pre>{table}</pre>",
    ]
    errors = [r for r in report.get("results", []) if r.get("error")]
    if errors:
        err_lines = [f"• <b>{_esc(r.get('label'))}</b>: {_esc(str(r.get('error'))[:120])}" for r in errors[:5]]
        lines.append("⚠️ <b>Notes/Errors:</b>\n" + "\n".join(err_lines))
    return "\n\n".join(lines)


def _format_http_summary(report: dict[str, Any]) -> str:
    egress = (report.get("sysinfo") or {}).get("egress") or {}
    loc = ", ".join(p for p in (egress.get("city"), egress.get("country")) if p) or "unknown"
    kind = "HLS (.m3u8)" if report.get("is_hls") else "Direct HTTP"
    table = _esc(report.get("table", ""))
    lines = [
        f"✅ <b>{kind} Bench Done</b>",
        f"📍 VM: <code>{_esc(loc)}</code> | URL: <code>{_esc(str(report.get('url', ''))[:60])}</code>",
        f"<pre>{table}</pre>",
    ]
    errors = [r for r in report.get("results", []) if r.get("error")]
    if errors:
        err_lines = [f"• <b>{_esc(r.get('label'))}</b>: {_esc(str(r.get('error'))[:120])}" for r in errors[:5]]
        lines.append("⚠️ <b>Notes/Errors:</b>\n" + "\n".join(err_lines))
    return "\n\n".join(lines)


async def _send_report_files(bot: Bot, chat_id: int, session: UserSession) -> None:
    for path in (session.last_json_path, session.last_csv_path):
        if path and Path(path).is_file():
            try:
                await bot.send_document(chat_id=chat_id, document=FSInputFile(path))
            except Exception as exc:
                log.warning("Failed to send report file %s: %s", path, exc)


def _help_text() -> str:
    return (
        "❓ <b>Telegram Speed & Stability Bench</b>\n\n"
        "<b>Commands:</b>\n"
        "/bench — Isolated MTProto library shootout & tuning sweeps\n"
        "/http — Real-world HTTP / HLS (.m3u8) download benchmark\n"
        "/sysinfo — Colab VM disk, RAM, egress IP & binaries\n"
        "/status — Current task status\n"
        "/export — Download latest JSON & CSV report\n"
        "/cancel — Cancel running benchmark or reset wizard\n\n"
        "<b>Metrics explained:</b>\n"
        "• <code>MiB/s</code>: binary MB/s (matches tglib-bench)\n"
        "• <code>Mbps</code>: megabits/sec (network pipe comparison)\n"
        "• <code>Stab</code>: 0–100 stability score (jitter, stalls, FloodWaits, retries)\n"
        "• <code>FW</code>: total FloodWait hits\n\n"
        "<i>Keep Colab benchmarks reasonable in file size & duration.</i>"
    )


def _is_allowed_message(settings: Settings, message: Message) -> bool:
    uid = message.from_user.id if message.from_user else None
    return settings.is_allowed(uid)


def _is_allowed_callback(settings: Settings, cb: CallbackQuery) -> bool:
    uid = cb.from_user.id if cb.from_user else None
    return settings.is_allowed(uid)


def build_dispatcher(settings: Settings, store: SessionStore) -> Dispatcher:
    dp = Dispatcher()
    r = Router()

    async def edit_cb(cb: CallbackQuery, text: str, reply_markup=None) -> None:
        if cb.message is not None:
            try:
                await cb.message.edit_text(text, reply_markup=reply_markup, disable_web_page_preview=True)
                return
            except Exception:
                pass
            await cb.message.answer(text, reply_markup=reply_markup, disable_web_page_preview=True)

    async def launch_mtproto_job(
        bot: Bot,
        chat_id: int,
        session: UserSession,
        *,
        worker_ids: list[str],
        tuning_preset: Optional[str] = None,
    ) -> None:
        async with session.lock:
            if session.is_running:
                return
            session.reset_for_new_run()
            session.state = State.RUNNING
            msg = await bot.send_message(
                chat_id=chat_id,
                text="⏳ <b>Starting MTProto Benchmark...</b>",
                reply_markup=running_kb(),
            )
            reporter = ProgressReporter(bot, chat_id, msg.message_id, interval_sec=settings.progress_edit_interval)

            async def on_progress(stage: str, payload: dict[str, Any]) -> None:
                if reporter.closed:
                    return
                if stage == "sysinfo":
                    await reporter.update("🔍 Checking Colab VM disk, RAM & egress IP...", reply_markup=running_kb())
                elif stage == "seed":
                    await reporter.update(
                        f"🎲 Generating {payload.get('size_mb')} MiB random seed file...",
                        reply_markup=running_kb(),
                    )
                elif stage == "venv":
                    await reporter.update(
                        f"📦 Preparing isolated venv for <b>{_esc(payload.get('worker'))}</b>...",
                        reply_markup=running_kb(),
                    )
                elif stage == "worker_start":
                    await reporter.update(
                        f"⚙️ Running <b>{_esc(payload.get('worker'))}</b> "
                        f"({payload.get('index')}/{payload.get('total_jobs')}, round {payload.get('round')})...",
                        reply_markup=running_kb(),
                        force=True,
                    )
                elif stage == "progress":
                    cur = int(payload.get("current", 0))
                    tot = int(payload.get("total", 0))
                    pct = (cur / tot * 100.0) if tot > 0 else 0.0
                    direction = "Upload" if payload.get("direction") == "upload" else "Download"
                    text = (
                        f"📡 <b>{_esc(payload.get('worker'))}</b> — {direction}\n\n"
                        f"<code>{format_bar(pct)}</code>\n"
                        f"⚡ {payload.get('inst_mib_s', 0):.2f} MiB/s | "
                        f"{format_size(cur)} / {format_size(tot)}"
                    )
                    await reporter.update(text, reply_markup=running_kb())
                elif stage == "flood_wait":
                    await reporter.update(
                        f"⏳ <b>{_esc(payload.get('worker'))}</b> hit FloodWait "
                        f"({payload.get('wait_sec')}s, #{payload.get('count')})",
                        reply_markup=running_kb(),
                    )

            async def runner() -> None:
                try:
                    report = await run_mtproto_suite(
                        settings,
                        worker_ids=worker_ids,
                        size_mb=session.size_mb,
                        message_link=session.message_link or None,
                        rounds=session.rounds,
                        tuning_preset=tuning_preset,
                        cancel_event=session.cancel_event,
                        on_progress=on_progress,
                    )
                    session.last_json_path = Path(report["json_path"])
                    session.last_csv_path = Path(report["csv_path"])
                    session.last_summary = _format_mtproto_summary(report)
                    session.state = State.DONE
                    await reporter.update(
                        session.last_summary,
                        reply_markup=results_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                    await _send_report_files(bot, chat_id, session)
                except asyncio.CancelledError:
                    session.state = State.CANCELLED
                    await reporter.update(
                        "🛑 MTProto benchmark cancelled.",
                        reply_markup=main_menu_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                except Exception as exc:
                    log.exception("MTProto benchmark failed")
                    session.state = State.ERROR
                    session.last_error = f"{type(exc).__name__}: {exc}"
                    await reporter.update(
                        f"❌ <b>Benchmark Error:</b>\n<code>{_esc(session.last_error)}</code>",
                        reply_markup=main_menu_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                finally:
                    session.active_task = None
                    session.tuning_preset = None

            session.active_task = asyncio.create_task(runner())

    async def launch_http_job(bot: Bot, chat_id: int, session: UserSession) -> None:
        async with session.lock:
            if session.is_running:
                return
            session.reset_for_new_run()
            session.state = State.RUNNING
            msg = await bot.send_message(
                chat_id=chat_id,
                text="⏳ <b>Starting HTTP / HLS Benchmark...</b>",
                reply_markup=running_kb(),
            )
            reporter = ProgressReporter(bot, chat_id, msg.message_id, interval_sec=settings.progress_edit_interval)
            url = session.http_url
            engines = list(ALL_HLS_ENGINES if is_hls_url(url) else ALL_DIRECT_ENGINES)

            async def on_progress(stage: str, payload: dict[str, Any]) -> None:
                if reporter.closed:
                    return
                if stage == "probe":
                    await reporter.update("🔍 Probing URL headers & free disk space...", reply_markup=running_kb())
                elif stage == "engine_start":
                    await reporter.update(
                        f"📥 Testing <b>{_esc(payload.get('engine'))}</b> "
                        f"({payload.get('index')}/{payload.get('total')})...",
                        reply_markup=running_kb(),
                        force=True,
                    )

            async def runner() -> None:
                try:
                    report = await run_http_suite(
                        settings,
                        url=url,
                        engines=engines,
                        connections=session.http_connections,
                        cancel_event=session.cancel_event,
                        on_progress=on_progress,
                    )
                    session.last_json_path = Path(report["json_path"])
                    session.last_csv_path = Path(report["csv_path"])
                    session.last_summary = _format_http_summary(report)
                    session.state = State.DONE
                    await reporter.update(
                        session.last_summary,
                        reply_markup=results_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                    await _send_report_files(bot, chat_id, session)
                except asyncio.CancelledError:
                    session.state = State.CANCELLED
                    await reporter.update(
                        "🛑 HTTP benchmark cancelled.",
                        reply_markup=main_menu_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                except Exception as exc:
                    log.exception("HTTP benchmark failed")
                    session.state = State.ERROR
                    session.last_error = f"{type(exc).__name__}: {exc}"
                    await reporter.update(
                        f"❌ <b>HTTP Bench Error:</b>\n<code>{_esc(session.last_error)}</code>",
                        reply_markup=main_menu_kb(),
                        force=True,
                        wait_if_flood=True,
                        close_after=True,
                    )
                finally:
                    session.active_task = None

            session.active_task = asyncio.create_task(runner())

    @r.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied. Private benchmark bot.")
            return
        await message.answer(
            "👋 <b>Telegram Speed & Stability Bench</b>\n\n"
            "Isolated benchmark suite inspired by <code>tglib-bench</code> and tuned "
            "for your Google Colab + <code>timepaas-bot</code> workflows.\n\n"
            "Choose a suite below:",
            reply_markup=main_menu_kb(),
        )

    @r.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        await message.answer(_help_text(), reply_markup=main_menu_kb())

    @r.message(Command("sysinfo"))
    async def cmd_sysinfo(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        info = await collect_sysinfo(settings.work_dir, include_egress=True)
        await message.answer(f"<pre>{_esc(format_sysinfo(info))}</pre>", reply_markup=main_menu_kb())

    @r.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        await message.answer(
            f"📊 <b>Status</b>\n"
            f"State: <code>{session.state.value}</code>\n"
            f"Workers: <code>{len(session.selected_workers)}</code> | Size: <code>{session.size_mb} MiB</code>\n"
            f"Last error: <code>{_esc(session.last_error or 'none')}</code>",
            reply_markup=main_menu_kb(),
        )

    @r.message(Command("export"))
    async def cmd_export(message: Message, bot: Bot) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        if not session.last_json_path and not session.last_csv_path:
            await message.answer("No completed benchmark report yet.", reply_markup=main_menu_kb())
            return
        await _send_report_files(bot, message.chat.id, session)

    @r.message(Command("bench"))
    async def cmd_bench(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        if session.is_running:
            await message.answer("⏳ A benchmark is already running. Use /cancel first.", reply_markup=running_kb())
            return
        session.state = State.CONFIG_MTPROTO
        if not session.selected_workers:
            session.selected_workers = list(DEFAULT_WORKER_ORDER)
        await message.answer(
            _mtproto_wizard_text(session),
            reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
        )

    @r.message(Command("http"))
    async def cmd_http(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        if session.is_running:
            await message.answer("⏳ A benchmark is already running. Use /cancel first.", reply_markup=running_kb())
            return
        session.state = State.CONFIG_HTTP
        await message.answer(
            "🌐 <b>HTTP / HLS Download Benchmark</b>\n\nPick a test URL or paste a custom direct / <code>.m3u8</code> link:",
            reply_markup=http_urls_kb(settings.http_test_urls),
        )

    @r.message(Command("cancel"))
    async def cmd_cancel(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        if session.is_running:
            session.cancel_event.set()
            await message.answer("🛑 Cancel requested. Stopping active worker cleanly...")
        else:
            session.clear_wizard()
            await message.answer("✅ Session reset.", reply_markup=main_menu_kb())

    # ALWAYS authorize CallbackQuery via cb.from_user (never cb.message.from_user!)
    @r.callback_query(F.data.startswith("menu:"))
    async def cb_menu(cb: CallbackQuery, bot: Bot) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        action = cb.data.split(":", 1)[1]
        session = store.get(cb.from_user.id)
        await cb.answer()

        if action == "home":
            await edit_cb(cb, "🏠 <b>Main Menu</b>", reply_markup=main_menu_kb())
        elif action == "bench":
            if session.is_running:
                await edit_cb(cb, "⏳ Benchmark already running.", reply_markup=running_kb())
                return
            session.state = State.CONFIG_MTPROTO
            await edit_cb(
                cb,
                _mtproto_wizard_text(session),
                reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
            )
        elif action == "http":
            if session.is_running:
                await edit_cb(cb, "⏳ Benchmark already running.", reply_markup=running_kb())
                return
            session.state = State.CONFIG_HTTP
            await edit_cb(
                cb,
                "🌐 <b>HTTP / HLS Download Benchmark</b>\n\nPick a URL or paste a custom direct / <code>.m3u8</code> link:",
                reply_markup=http_urls_kb(settings.http_test_urls),
            )
        elif action == "sysinfo":
            info = await collect_sysinfo(settings.work_dir, include_egress=True)
            await edit_cb(cb, f"<pre>{_esc(format_sysinfo(info))}</pre>", reply_markup=main_menu_kb())
        elif action == "status":
            await edit_cb(
                cb,
                f"📊 <b>Status</b>\nState: <code>{session.state.value}</code>\n"
                f"Last error: <code>{_esc(session.last_error or 'none')}</code>",
                reply_markup=main_menu_kb(),
            )
        elif action == "export":
            if cb.message is not None and (session.last_json_path or session.last_csv_path):
                await _send_report_files(bot, cb.message.chat.id, session)
            elif cb.message is not None:
                await cb.message.answer("No completed report yet.", reply_markup=main_menu_kb())
        elif action == "help":
            await edit_cb(cb, _help_text(), reply_markup=main_menu_kb())

    @r.callback_query(F.data.startswith("mtw:"))
    async def cb_toggle_worker(cb: CallbackQuery) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if session.is_running:
            await cb.answer("⏳ Wait for current run to finish", show_alert=True)
            return
        wid = cb.data.split(":", 1)[1]
        if wid not in WORKER_SPECS:
            await cb.answer("Unknown worker", show_alert=True)
            return
        session.state = State.CONFIG_MTPROTO
        if wid in session.selected_workers:
            session.selected_workers.remove(wid)
        else:
            session.selected_workers.append(wid)
        await cb.answer()
        await edit_cb(
            cb,
            _mtproto_wizard_text(session),
            reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
        )

    @r.callback_query(F.data.startswith("mts:"))
    async def cb_size(cb: CallbackQuery) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if session.is_running:
            await cb.answer("⏳ Running", show_alert=True)
            return
        try:
            chosen = int(cb.data.split(":", 1)[1])
        except ValueError:
            await cb.answer("Invalid size", show_alert=True)
            return
        session.size_mb = min(settings.max_file_size_mb, max(1, chosen))
        session.message_link = ""
        session.state = State.CONFIG_MTPROTO
        await cb.answer()
        await edit_cb(
            cb,
            _mtproto_wizard_text(session),
            reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
        )

    @r.callback_query(F.data.startswith("mtr:"))
    async def cb_rounds(cb: CallbackQuery) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if session.is_running:
            await cb.answer("⏳ Running", show_alert=True)
            return
        try:
            session.rounds = max(1, min(3, int(cb.data.split(":", 1)[1])))
        except ValueError:
            await cb.answer("Invalid rounds", show_alert=True)
            return
        session.state = State.CONFIG_MTPROTO
        await cb.answer()
        await edit_cb(
            cb,
            _mtproto_wizard_text(session),
            reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
        )

    @r.callback_query(F.data.startswith("mtp:"))
    async def cb_mtproto_action(cb: CallbackQuery, bot: Bot) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        action = cb.data.split(":", 1)[1]
        if session.is_running:
            await cb.answer("⏳ Benchmark already running", show_alert=True)
            return
        if action == "link":
            session.state = State.WAITING_MESSAGE_LINK
            await cb.answer()
            await edit_cb(
                cb,
                "🔗 Send a Telegram message link (e.g. <code>https://t.me/c/1234567890/42</code> or <code>https://t.me/channel/42</code>).\nUse /cancel to abort.",
            )
            return
        if cb.message is None:
            await cb.answer("No chat context", show_alert=True)
            return
        if action == "kurigram_tune":
            await cb.answer("Starting Kurigram tuning sweep")
            await launch_mtproto_job(
                bot, cb.message.chat.id, session,
                worker_ids=["kurigram_fast"], tuning_preset="timepaas_vs_conns",
            )
        elif action == "ft_tune":
            await cb.answer("Starting FastTelethon tuning sweep")
            await launch_mtproto_job(
                bot, cb.message.chat.id, session,
                worker_ids=["fasttelethon"], tuning_preset="fasttelethon_conns",
            )
        elif action == "start":
            if session.state not in (State.CONFIG_MTPROTO, State.DONE, State.CANCELLED, State.ERROR) or not session.selected_workers:
                await cb.answer("Select at least 1 worker in /bench first", show_alert=True)
                return
            await cb.answer("Starting MTProto benchmark")
            await launch_mtproto_job(
                bot, cb.message.chat.id, session,
                worker_ids=list(session.selected_workers),
            )
        else:
            await cb.answer("Unknown action", show_alert=True)

    @r.callback_query(F.data.startswith("htu:"))
    async def cb_http_url(cb: CallbackQuery) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if session.is_running:
            await cb.answer("⏳ Running", show_alert=True)
            return
        val = cb.data.split(":", 1)[1]
        if val == "custom":
            session.state = State.WAITING_HTTP_URL
            await cb.answer()
            await edit_cb(
                cb,
                "✏️ Paste a direct HTTP/HTTPS file link or <code>.m3u8</code> HLS playlist URL:",
            )
            return
        try:
            idx = int(val)
            session.http_url = settings.http_test_urls[idx]
        except (ValueError, IndexError):
            await cb.answer("Invalid URL selection", show_alert=True)
            return
        session.state = State.CONFIG_HTTP
        await cb.answer()
        await edit_cb(
            cb,
            f"🌐 URL: <code>{_esc(session.http_url[:80])}</code>\nChoose max connections (aria2c / aiohttp_range):",
            reply_markup=http_conn_kb(session.http_connections),
        )

    @r.callback_query(F.data.startswith("htc:"))
    async def cb_http_conn(cb: CallbackQuery, bot: Bot) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if session.is_running:
            await cb.answer("⏳ Running", show_alert=True)
            return
        val = cb.data.split(":", 1)[1]
        if val == "start":
            if not session.http_url:
                await cb.answer("Pick a URL via /http first", show_alert=True)
                return
            if cb.message is None:
                await cb.answer("No chat context", show_alert=True)
                return
            await cb.answer("Starting HTTP benchmark")
            await launch_http_job(bot, cb.message.chat.id, session)
            return
        try:
            session.http_connections = max(1, min(16, int(val)))
        except ValueError:
            await cb.answer("Invalid connection count", show_alert=True)
            return
        await cb.answer()
        await edit_cb(
            cb,
            f"🌐 URL: <code>{_esc(session.http_url[:80])}</code>\nMax connections: <b>{session.http_connections}</b>",
            reply_markup=http_conn_kb(session.http_connections),
        )

    @r.callback_query(F.data == "run:cancel")
    async def cb_cancel_run(cb: CallbackQuery) -> None:
        if not _is_allowed_callback(settings, cb):
            await cb.answer("⛔ Access denied", show_alert=True)
            return
        session = store.get(cb.from_user.id)
        if not session.is_running:
            await cb.answer("No active run", show_alert=True)
            return
        session.cancel_event.set()
        await cb.answer("Cancellation requested")

    @r.message(F.text & ~F.text.startswith("/"))
    async def handle_text(message: Message) -> None:
        if not _is_allowed_message(settings, message):
            await message.answer("⛔ Access denied.")
            return
        session = store.get(message.from_user.id)
        text = (message.text or "").strip()

        if session.state == State.WAITING_MESSAGE_LINK:
            if not text.startswith(("https://t.me/", "https://telegram.me/", "https://telegram.dog/")):
                await message.answer("❌ Send a valid <code>https://t.me/...</code> message link.")
                return
            session.message_link = text
            session.state = State.CONFIG_MTPROTO
            await message.answer(
                _mtproto_wizard_text(session),
                reply_markup=mtproto_config_kb(session.selected_workers, session.size_mb, session.rounds),
            )
        elif session.state == State.WAITING_HTTP_URL:
            if not text.startswith(("http://", "https://")):
                await message.answer("❌ Send a valid <code>http://</code> or <code>https://</code> URL.")
                return
            session.http_url = text
            session.state = State.CONFIG_HTTP
            await message.answer(
                f"🌐 URL: <code>{_esc(text[:80])}</code>\nChoose max connections:",
                reply_markup=http_conn_kb(session.http_connections),
            )

    dp.include_router(r)
    return dp


async def run_bot() -> None:
    if sys.platform != "win32":
        try:
            import uvloop  # type: ignore

            uvloop.install()
        except Exception:
            pass

    try:
        settings = load_settings(require_bot_token=True)
    except ConfigError as exc:
        log.critical("Configuration error: %s", exc)
        raise SystemExit(1) from exc

    settings.ensure_dirs()
    log.info("Starting Control Bot | %s", settings.masked_summary())
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    store = SessionStore(
        default_size_mb=settings.default_file_size_mb,
        default_aria2_connections=settings.default_aria2_connections,
    )
    dp = build_dispatcher(settings, store)
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot)
    finally:
        for session in store.all_sessions().values():
            if session.active_task and not session.active_task.done():
                session.cancel_event.set()
                session.active_task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_bot())
