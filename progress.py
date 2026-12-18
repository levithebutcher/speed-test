"""
progress.py — Live progress message formatting aur editing.

Do kaam:
1. Progress bar + speed + ETA ka text banana (format functions)
2. Telegram message ko throttled edit karna (ProgressReporter class)

Rate limiting: PROGRESS_EDIT_INTERVAL seconds ke andar sirf ek edit.
"""

from __future__ import annotations

import time
from typing import Optional

from pyrogram import Client
from pyrogram.errors import FloodWait, MessageNotModified

from config import PROGRESS_EDIT_INTERVAL


# ---------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------
def format_bar(percent: float, width: int = 16) -> str:
    """Text progress bar: [████████░░░░░░░░] 52%"""
    percent = max(0.0, min(100.0, percent))
    filled = int(width * percent / 100)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {percent:.0f}%"


def format_size(bytes_: int) -> str:
    """Bytes ko human-readable size mein: 1.2 GB, 520 MB, etc."""
    if bytes_ < 1024:
        return f"{bytes_} B"
    elif bytes_ < 1024 * 1024:
        return f"{bytes_ / 1024:.1f} KB"
    elif bytes_ < 1024 * 1024 * 1024:
        return f"{bytes_ / (1024 * 1024):.1f} MB"
    else:
        return f"{bytes_ / (1024 ** 3):.2f} GB"


def format_eta(seconds: float) -> str:
    """Seconds ko ETA format mein: 1m 23s, 45s, etc."""
    if seconds <= 0 or seconds > 86400:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    else:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


def format_download_message(
    engine: str,
    connections: int,
    downloaded: int,
    total: int,
    speed_mbps: float,
    elapsed: float,
) -> str:
    """Download progress message ka full text."""
    percent = (downloaded / total * 100) if total > 0 else 0
    eta = (total - downloaded) / (speed_mbps * 1024 * 1024) if speed_mbps > 0 else 0

    conn_str = f" ({connections} conn)" if connections > 1 else ""
    return (
        f"📥 **Download — {engine}{conn_str}**\n\n"
        f"{format_bar(percent)}\n"
        f"⚡ Speed: {speed_mbps:.2f} MB/s\n"
        f"📦 {format_size(downloaded)} / {format_size(total)}\n"
        f"⏱ ETA: {format_eta(eta)}"
    )


def format_upload_message(
    uploaded: int,
    total: int,
    speed_mbps: float,
) -> str:
    """Upload progress message ka full text."""
    percent = (uploaded / total * 100) if total > 0 else 0
    eta = (total - uploaded) / (speed_mbps * 1024 * 1024) if speed_mbps > 0 else 0

    return (
        f"📤 **Upload — Telegram**\n\n"
        f"{format_bar(percent)}\n"
        f"⚡ Speed: {speed_mbps:.2f} MB/s\n"
        f"📦 {format_size(uploaded)} / {format_size(total)}\n"
        f"⏱ ETA: {format_eta(eta)}"
    )


def format_result_table(results: list[dict]) -> str:
    """Multiple engine results ka comparison table (monospace)."""
    lines = ["```", f"{'Engine':<18}{'Time':>8}{'Speed':>12}", "-" * 38]
    for r in results:
        if not r.get("success"):
            lines.append(f"{r['engine']:<18}{'FAIL':>8}{'—':>12}")
            continue
        engine = r["engine"]
        if r.get("connections", 1) > 1:
            engine = f"{engine} ({r['connections']}c)"
        lines.append(
            f"{engine:<18}{r['time_sec']:>7.1f}s{r['speed_mbps']:>10.1f} MB/s"
        )
    lines.append("```")
    return "\n".join(lines)


# ---------------------------------------------------------------
# ProgressReporter — throttled message editing
# ---------------------------------------------------------------
class ProgressReporter:
    """
    Ek Telegram message ko throttle ke saath edit karta hai.

    Usage:
        reporter = ProgressReporter(client, chat_id, message_id)
        reporter.update("Download ho raha hai...")
        reporter.update("50% ho gaya...")
    """

    def __init__(
        self,
        client: Client,
        chat_id: int,
        message_id: int,
        interval: int = PROGRESS_EDIT_INTERVAL,
    ):
        self.client = client
        self.chat_id = chat_id
        self.message_id = message_id
        self.interval = interval
        self._last_edit = 0.0
        self._last_text: Optional[str] = None

    async def update(self, text: str, force: bool = False) -> None:
        """Message edit karo — agar interval beet gaya ho."""
        now = time.time()

        # Same text dobara mat bhejo
        if text == self._last_text:
            return

        # Interval check
        if not force and now - self._last_edit < self.interval:
            return

        try:
            await self.client.edit_message_text(
                chat_id=self.chat_id,
                message_id=self.message_id,
                text=text,
            )
            self._last_edit = now
            self._last_text = text

        except MessageNotModified:
            pass  # content same hai, koi baat nahi

        except FloodWait as e:
            # Telegram ne rate limit kiya — interval badhao
            wait = e.value if hasattr(e, "value") else 30
            self._last_edit = now + wait
            # Next edit wait ke baad