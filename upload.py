"""
upload.py — Telegram upload via Pyrogram.

Pyrogram client se file send karta hai aur upload speed measure karta hai.
Progress callback throttled hai (config.PROGRESS_EDIT_INTERVAL se),
taaki Telegram API rate limit na trigger ho.

Return format:
    {
        "success": True/False,
        "time_sec": 34.8,
        "size_bytes": 1048576000,
        "size_mb": 1000.0,
        "speed_mbps": 28.7,
        "message_id": 12345,
        "error": None or "...",
    }
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Callable, Optional

from pyrogram import Client
from pyrogram.errors import FloodWait

from config import PROGRESS_EDIT_INTERVAL
from state import is_cancelled

log = logging.getLogger(__name__)


# ---------------------------------------------------------------
# Progress callback factory
# ---------------------------------------------------------------
def make_progress_callback(
    on_progress: Optional[Callable[[int, int, float], None]] = None,
    interval: int = PROGRESS_EDIT_INTERVAL,
) -> Callable[[int, int], None]:
    """
    Throttled progress callback banata hai.

    on_progress(sent_bytes, total_bytes, speed_mbps) — user ka handler.
    Pyrogram har chunk pe callback call karega, lekin hum sirf
    `interval` seconds mein ek baar user handler ko call karenge.
    """
    started_at = time.monotonic()
    last_call = {"t": None, "sent": 0}

    def callback(current: int, total: int) -> None:
        now = time.monotonic()
        previous_call = last_call["t"]
        if previous_call is not None and now - previous_call < interval:
            return
        elapsed = now - (previous_call if previous_call is not None else started_at)
        # Instantaneous speed (last interval ke andar)
        delta_bytes = current - last_call["sent"]
        if elapsed > 0 and delta_bytes > 0:
            speed = (delta_bytes / (1024 * 1024)) / elapsed
        else:
            speed = 0.0
        last_call["t"] = now
        last_call["sent"] = current

        if on_progress:
            try:
                on_progress(current, total, speed)
            except Exception as exc:
                log.warning("Upload progress callback failed: %s", exc)

    return callback


# ---------------------------------------------------------------
# Upload function
# ---------------------------------------------------------------
async def upload_to_telegram(
    client: Client,
    chat_id: int,
    file_path: Path,
    user_id: int,
    caption: Optional[str] = None,
    on_progress: Optional[Callable[[int, int, float], None]] = None,
    interval: int = PROGRESS_EDIT_INTERVAL,
) -> dict:
    """
    File ko Telegram pe upload karo aur speed measure karo.

    Args:
        client: Pyrogram client (already started)
        chat_id: Kahan bhejna hai (user ka chat)
        file_path: Local file path
        user_id: Cancellation check ke liye
        caption: Optional caption
        on_progress: Progress callback (sent, total, speed_mbps)
        interval: Progress edit interval (seconds)

    Returns:
        dict with success, time_sec, speed_mbps, message_id, error
    """
    file_path = Path(file_path)
    if not file_path.exists():
        return _result(False, 0, 0, None, f"File nahi mili: {file_path}")

    size = file_path.stat().st_size
    if size <= 0:
        return _result(False, 0, 0, None, "File empty hai")

    progress_cb = make_progress_callback(on_progress, interval)
    start = time.time()

    def cancellable_progress(current: int, total: int) -> None:
        if is_cancelled(user_id):
            raise asyncio.CancelledError()
        progress_cb(current, total)

    try:
        message = await client.send_document(
            chat_id=chat_id,
            document=str(file_path),
            caption=caption or f"📤 Upload test: {file_path.name}",
            progress=cancellable_progress,
        )
        elapsed = time.time() - start
        speed = (size / (1024 * 1024)) / elapsed if elapsed > 0 else 0

        return _result(
            success=True,
            time_sec=elapsed,
            size_bytes=size,
            message_id=message.id,
        )

    except FloodWait as e:
        # Telegram ne rate limit kiya — wait karke retry karo
        wait = e.value if hasattr(e, "value") else 30
        error = f"FloodWait: {wait}s — rate limit. Interval badhao."
        return _result(False, time.time() - start, size, None, error)

    except Exception as e:
        return _result(
            False,
            time.time() - start,
            size,
            None,
            f"{type(e).__name__}: {e}",
        )


# ---------------------------------------------------------------
# Result helper
# ---------------------------------------------------------------
def _result(
    success: bool,
    time_sec: float,
    size_bytes: int,
    message_id: Optional[int],
    error: Optional[str] = None,
) -> dict:
    return {
        "success": success,
        "time_sec": round(time_sec, 2),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "speed_mbps": round(
            (size_bytes / (1024 * 1024)) / time_sec if time_sec > 0 else 0, 2
        ),
        "message_id": message_id,
        "error": error,
    }


# ---------------------------------------------------------------
# Quick check — kya file upload ke liye ready hai?
# ---------------------------------------------------------------
def validate_for_upload(file_path: Path) -> tuple[bool, str]:
    """File upload ke liye valid hai?"""
    file_path = Path(file_path)
    if not file_path.exists():
        return False, f"File nahi mili: {file_path}"
    size = file_path.stat().st_size
    if size <= 0:
        return False, "File empty hai"
    # Pyrogram ka default limit 2GB hai (premium ke liye 4GB)
    if size > 2 * 1024 * 1024 * 1024:
        return False, f"File {size / (1024**3):.1f} GB — 2GB limit se zyada"
    return True, ""