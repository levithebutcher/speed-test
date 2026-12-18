"""
main.py — Bot entry point.

Pyrogram client start karta hai, handlers register karta hai,
aur test orchestration (download → upload) karta hai.

Run: python main.py
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

import config
from download import check_size_limit, run_download
from keyboards import (
    cancel_confirm_keyboard,
    confirm_keyboard,
    connections_keyboard,
    engine_keyboard,
    main_menu,
    result_keyboard,
    running_keyboard,
    url_keyboard,
)
from progress import (
    ProgressReporter,
    format_download_message,
    format_result_table,
    format_upload_message,
)
from state import (
    State,
    can_start_test,
    get_session,
    is_cancelled,
    mark_cancelled,
    reset_session,
    set_state,
)
from upload import upload_to_telegram, validate_for_upload

# ---------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("leech")

# ---------------------------------------------------------------
# Pyrogram client
# ---------------------------------------------------------------
app = Client(
    "leech_speed_bot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
)


# ---------------------------------------------------------------
# Access check decorator
# ---------------------------------------------------------------
def is_allowed_msg(message: Message) -> bool:
    if not config.is_allowed(message.from_user.id):
        return False
    return True


def is_allowed_cb(cb: CallbackQuery) -> bool:
    return config.is_allowed(cb.from_user.id)


async def deny(message: Message) -> None:
    await message.reply("⛔ Access denied. Yeh private bot hai.")


# ---------------------------------------------------------------
# /start
# ---------------------------------------------------------------
@app.on_message(filters.command("start"))
async def cmd_start(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    await message.reply(
        "👋 **Leech Speed Tester Bot**\n\n"
        "Main tumhe different download engines (wget/curl/aria2c) "
        "aur Telegram upload ka speed test karne deta hoon.\n\n"
        "**Kaise use karein:**\n"
        "1️⃣ Neeche button dabao ya /test bhejo\n"
        "2️⃣ Test URL choose karo ya custom bhejo\n"
        "3️⃣ Engine + connections choose karo\n"
        "4️⃣ Result table dekho\n\n"
        "⚠️ Sirf testing ke liye. Colab ToS ka dhyan rakho.",
        reply_markup=main_menu(),
    )


# ---------------------------------------------------------------
# /test
# ---------------------------------------------------------------
@app.on_message(filters.command("test"))
async def cmd_test(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    user_id = message.from_user.id
    if not can_start_test(user_id):
        return await message.reply("⏳ Ek test already chal raha hai. /cancel karo pehle.")

    session = get_session(user_id)
    session.reset()
    set_state(user_id, State.WAITING_LINK)

    await message.reply(
        "🔗 **Test URL choose karo:**\n\n"
        "Predefined URLs neeche hain, ya 'Custom URL' dabao.",
        reply_markup=url_keyboard(),
    )


# ---------------------------------------------------------------
# /cancel
# ---------------------------------------------------------------
@app.on_message(filters.command("cancel"))
async def cmd_cancel(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    user_id = message.from_user.id
    session = get_session(user_id)

    if session.state == State.RUNNING:
        mark_cancelled(user_id)
        await message.reply("🛑 Cancel request bheja. Test ruk jayega...")
    else:
        reset_session(user_id)
        await message.reply("✅ Session reset. /test se naya test shuru karo.")


# ---------------------------------------------------------------
# /status
# ---------------------------------------------------------------
@app.on_message(filters.command("status"))
async def cmd_status(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    session = get_session(message.from_user.id)
    await message.reply(
        f"📊 **Status**\n"
        f"State: `{session.state.value}`\n"
        f"URL: `{(session.url or '-')[:50]}`\n"
        f"Engine: `{session.engine or '-'}`\n"
        f"Connections: `{session.connections}`",
        reply_markup=main_menu(),
    )


# ---------------------------------------------------------------
# /help
# ---------------------------------------------------------------
@app.on_message(filters.command("help"))
async def cmd_help(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    await message.reply(
        "❓ **Help**\n\n"
        "**Commands:**\n"
        "/test — Naya test shuru\n"
        "/status — Current status\n"
        "/cancel — Chal raha test cancel\n"
        "/help — Yeh message\n\n"
        "**Test kaise hota hai:**\n"
        "1. URL choose karo (Liquid Web / Cloudflare / SG)\n"
        "2. Engine choose karo — wget, curl, ya aria2c\n"
        "3. aria2c ke liye connections choose karo (4/8/16/32)\n"
        "4. Confirm karo — download + upload test chalega\n"
        "5. Result table milega\n\n"
        "**Speed tips:**\n"
        "• aria2c usually fastest hai (multi-connection)\n"
        "• Progress edit interval badhao agar FloodWait aaye",
        reply_markup=main_menu(),
    )


# ---------------------------------------------------------------
# Callback: menu:*
# ---------------------------------------------------------------
@app.on_callback_query(filters.regex(r"^menu:"))
async def cb_menu(client: Client, cb: CallbackQuery):
    if not is_allowed_cb(cb):
        return await cb.answer("⛔ Access denied", show_alert=True)

    action = cb.data.split(":", 1)[1]
    await cb.answer()

    if action == "test":
        await cmd_test(client, cb.message)
    elif action == "status":
        await cmd_status(client, cb.message)
    elif action == "help":
        await cmd_help(client, cb.message)


# ---------------------------------------------------------------
# Callback: url:*
# ---------------------------------------------------------------
@app.on_callback_query(filters.regex(r"^url:"))
async def cb_url(client: Client, cb: CallbackQuery):
    if not is_allowed_cb(cb):
        return await cb.answer("⛔ Access denied", show_alert=True)

    user_id = cb.from_user.id
    session = get_session(user_id)
    value = cb.data.split(":", 1)[1]
    await cb.answer()

    if value == "custom":
        set_state(user_id, State.WAITING_LINK)
        await cb.message.edit_text(
            "✏️ **Custom URL bhejo**\n\n"
            "Direct download link (http/https) paste karo.",
        )
        return

    try:
        idx = int(value)
        url = config.TEST_URLS[idx]
    except (ValueError, IndexError):
        return await cb.message.edit_text("❌ Invalid URL selection.")

    session.url = url
    set_state(user_id, State.WAITING_ENGINE)

    await cb.message.edit_text(
        f"✅ URL set: `{url[:60]}`\n\n"
        f"**Engine choose karo:**",
        reply_markup=engine_keyboard(),
    )


# ---------------------------------------------------------------
# Callback: engine:*
# ---------------------------------------------------------------
@app.on_callback_query(filters.regex(r"^engine:"))
async def cb_engine(client: Client, cb: CallbackQuery):
    if not is_allowed_cb(cb):
        return await cb.answer("⛔ Access denied", show_alert=True)

    user_id = cb.from_user.id
    session = get_session(user_id)
    value = cb.data.split(":", 1)[1]
    await cb.answer()

    if value == "back":
        set_state(user_id, State.WAITING_LINK)
        await cb.message.edit_text(
            "🔗 **Test URL choose karo:**",
            reply_markup=url_keyboard(),
        )
        return

    session.engine = value

    if value == "aria2c":
        set_state(user_id, State.WAITING_CONN)
        await cb.message.edit_text(
            "⚙️ **aria2c connections choose karo:**\n\n"
            "Zyada connections = zyada speed (usually).",
            reply_markup=connections_keyboard(),
        )
    else:
        set_state(user_id, State.WAITING_CONFIRM)
        await cb.message.edit_text(
            f"📋 **Test Plan:**\n"
            f"• URL: `{session.url[:50]}`\n"
            f"• Engine: `{session.engine}`\n"
            f"• Upload: Telegram\n\n"
            f"Confirm karo?",
            reply_markup=confirm_keyboard(),
        )


# ---------------------------------------------------------------
# Callback: conn:*
# ---------------------------------------------------------------
@app.on_callback_query(filters.regex(r"^conn:"))
async def cb_conn(client: Client, cb: CallbackQuery):
    if not is_allowed_cb(cb):
        return await cb.answer("⛔ Access denied", show_alert=True)

    user_id = cb.from_user.id
    session = get_session(user_id)
    await cb.answer()

    try:
        session.connections = int(cb.data.split(":", 1)[1])
    except ValueError:
        return await cb.message.edit_text("❌ Invalid connections.")

    set_state(user_id, State.WAITING_CONFIRM)
    await cb.message.edit_text(
        f"📋 **Test Plan:**\n"
        f"• URL: `{session.url[:50]}`\n"
        f"• Engine: `{session.engine} ({session.connections} conn)`\n"
        f"• Upload: Telegram\n\n"
        f"Confirm karo?",
        reply_markup=confirm_keyboard(),
    )


# ---------------------------------------------------------------
# Callback: confirm:*
# ---------------------------------------------------------------
@app.on_callback_query(filters.regex(r"^confirm:"))
async def cb_confirm(client: Client, cb: CallbackQuery):
    if not is_allowed_cb(cb):
        return await cb.answer("⛔ Access denied", show_alert=True)

    user_id = cb.from_user.id
    session = get_session(user_id)
    value = cb.data.split(":", 1)[1]
    await cb.answer()

    if value == "cancel":
        if session.state == State.RUNNING:
            mark_cancelled(user_id)
            await cb.message.edit_text("🛑 Cancel request bheja...")
        else:
            reset_session(user_id)
            await cb.message.edit_text("❌ Cancelled. /test se naya test shuru karo.")
        return

    if value == "cancel_yes":
        mark_cancelled(user_id)
        await cb.message.edit_text("🛑 Cancel request bheja...")
        return

    if value == "cancel_no":
        await cb.message.edit_text(
            "✅ Test chalta rahega.",
            reply_markup=running_keyboard(),
        )
        return

    if value == "start":
        if not can_start_test(user_id):
            return await cb.answer("⏳ Test already chal raha hai", show_alert=True)

        set_state(user_id, State.RUNNING)
        session.started_at = time.time()

        # Progress message banao
        progress_msg = await cb.message.edit_text(
            "⏳ Test shuru ho raha hai...",
            reply_markup=running_keyboard(),
        )
        session.progress_message_id = progress_msg.id

        # Orchestrator chalao
        asyncio.create_task(run_test(client, user_id))


# ---------------------------------------------------------------
# Text handler — custom URL ke liye
# ---------------------------------------------------------------
@app.on_message(filters.text & ~filters.command(["start", "test", "cancel", "status", "help"]))
async def handle_text(client: Client, message: Message):
    if not is_allowed_msg(message):
        return await deny(message)

    user_id = message.from_user.id
    session = get_session(user_id)

    if session.state != State.WAITING_LINK:
        return  # ignore — koi aur text

    url = message.text.strip()
    if not url.startswith(("http://", "https://")):
        return await message.reply("❌ Valid URL bhejo (http:// ya https:// se shuru).")

    session.url = url
    set_state(user_id, State.WAITING_ENGINE)

    await message.reply(
        f"✅ URL set: `{url[:60]}`\n\n**Engine choose karo:**",
        reply_markup=engine_keyboard(),
    )


# ---------------------------------------------------------------
# Orchestrator: run_test
# ---------------------------------------------------------------
async def run_test(client: Client, user_id: int):
    """
    Download → Upload sequence.

    Multiple engines (agar "all" choose kiya) sequential chalte hain.
    Har engine ka result collect hota hai, phir table banta hai.
    """
    session = get_session(user_id)
    chat_id = user_id  # private chat

    reporter = ProgressReporter(
        client=client,
        chat_id=chat_id,
        message_id=session.progress_message_id,
    )

    engines = (
        ["wget", "curl", "aria2c"]
        if session.engine == "all"
        else [session.engine]
    )

    results = []
    successful_results = []
    upload_candidates = []
    try:
        # Size check pehle
        await reporter.update("🔍 URL check kar raha hoon...")

        for engine in engines:
            if is_cancelled(user_id):
                raise asyncio.CancelledError()

            await reporter.update(
                f"📥 **Download — {engine}**\n\n"
                f"Shuru ho raha hai..."
            )

            # Download (blocking subprocess ko thread mein chalao)
            result = await asyncio.to_thread(
                run_download,
                engine,
                session.url,
                user_id,
                session.connections,
            )
            results.append(result)

            if not result["success"]:
                log.warning(f"Download fail: {result['error']}")
                continue
            successful_results.append(result)

            # Size limit check
            ok, msg = check_size_limit(result["size_bytes"])
            if not ok:
                log.warning(f"Size limit: {msg}")
                continue
            upload_candidates.append(result)

        if is_cancelled(user_id):
            raise asyncio.CancelledError()

        # Final result table
        if results:
            table = format_result_table(results)
            if successful_results:
                upload_summary = (
                    "📤 Upload test skipped: successful downloads exceeded "
                    "the configured size limit."
                )
            else:
                upload_summary = "📤 Upload test skipped: no download succeeded."
            if upload_candidates:
                best_result = max(
                    upload_candidates,
                    key=lambda result: result["speed_mbps"],
                )
                engine = best_result["engine"]
                await reporter.update(
                    f"📥 **Preparing upload sample — {engine}**\n\n"
                    "Downloading the test file again..."
                )
                sample = await asyncio.to_thread(
                    run_download,
                    engine,
                    session.url,
                    user_id,
                    session.connections,
                    keep_file=True,
                )
                if is_cancelled(user_id):
                    raise asyncio.CancelledError()
                sample_path = sample.get("file_path")
                if not sample["success"] or not sample_path:
                    log.warning(
                        "Could not prepare Telegram upload sample: %s",
                        sample["error"],
                    )
                    upload_summary = (
                        f"📤 Upload test failed while preparing the "
                        f"{engine} sample."
                    )
                else:
                    sample_path = Path(sample_path)
                    try:
                        sample_ok, sample_error = check_size_limit(
                            sample["size_bytes"]
                        )
                        if sample_ok:
                            sample_ok, sample_error = validate_for_upload(sample_path)
                        if not sample_ok:
                            upload_summary = (
                                f"📤 Upload test skipped: {sample_error}"
                            )
                        else:
                            await reporter.update(
                                "📤 **Upload — Telegram**\n\n"
                                "Sending the test file to your private chat..."
                            )

                            def on_upload_progress(
                                uploaded: int,
                                total: int,
                                speed_mbps: float,
                            ) -> None:
                                task = asyncio.create_task(
                                    reporter.update(
                                        format_upload_message(
                                            uploaded,
                                            total,
                                            speed_mbps,
                                        )
                                    )
                                )

                                def log_progress_error(
                                    completed: asyncio.Task,
                                ) -> None:
                                    if completed.cancelled():
                                        return
                                    error = completed.exception()
                                    if error:
                                        log.warning(
                                            "Upload progress update failed: %s",
                                            error,
                                        )

                                task.add_done_callback(log_progress_error)

                            upload_result = await upload_to_telegram(
                                client=client,
                                chat_id=chat_id,
                                file_path=sample_path,
                                user_id=user_id,
                                on_progress=on_upload_progress,
                            )

                            if upload_result["success"]:
                                upload_summary = (
                                    f"📤 Telegram upload: "
                                    f"{upload_result['speed_mbps']:.2f} MB/s "
                                    f"({upload_result['time_sec']:.2f}s)"
                                )
                            else:
                                log.warning(
                                    "Telegram upload failed: %s",
                                    upload_result["error"],
                                )
                                upload_summary = (
                                    "📤 Telegram upload failed; "
                                    "see application logs for details."
                                )
                    finally:
                        sample_path.unlink(missing_ok=True)

            summary = f"✅ **Test Complete!**\n\n{table}\n\n{upload_summary}"
        else:
            summary = "❌ Koi test successful nahi hua. Logs check karo."

        await reporter.update(summary, force=True)
        await client.send_message(
            chat_id,
            "🔁 Dobara test karne ke liye button dabao.",
            reply_markup=result_keyboard(),
        )

    except asyncio.CancelledError:
        await reporter.update("🛑 Test cancelled.", force=True)
        log.info(f"Test cancelled for user {user_id}")

    except Exception as e:
        log.exception("run_test error")
        await reporter.update(
            f"❌ Error: `{type(e).__name__}: {e}`",
            force=True,
        )

    finally:
        set_state(user_id, State.DONE)
        reset_session(user_id)


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def main():
    log.info("Bot starting...")
    log.info(f"Config: {config.summary()}")
    log.info(f"Admin ID: {config.ADMIN_ID}")
    log.info(f"Allowed users: {len(config.ALLOWED_USER_SET)}")

    app.run()


if __name__ == "__main__":
    main()