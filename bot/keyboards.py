"""
bot/keyboards.py — aiogram 3 InlineKeyboardMarkup builders.
"""

from __future__ import annotations

from urllib.parse import urlparse

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bench.workers_spec import WORKER_SPECS


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🚀 MTProto Bench", callback_data="menu:bench"),
            InlineKeyboardButton(text="🌐 HTTP / HLS Bench", callback_data="menu:http"),
        ],
        [
            InlineKeyboardButton(text="💻 Sysinfo", callback_data="menu:sysinfo"),
            InlineKeyboardButton(text="📊 Status", callback_data="menu:status"),
        ],
        [
            InlineKeyboardButton(text="📁 Export Last", callback_data="menu:export"),
            InlineKeyboardButton(text="❓ Help", callback_data="menu:help"),
        ],
    ])


def mtproto_config_kb(selected: list[str], size_mb: int, rounds: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    worker_ids = list(WORKER_SPECS.keys())
    for i in range(0, len(worker_ids), 2):
        pair = worker_ids[i:i + 2]
        row = []
        for wid in pair:
            spec = WORKER_SPECS[wid]
            mark = "✅" if wid in selected else "⬜"
            short = spec.label.replace(" + tgcrypto", "").replace(" (default)", " (def)")
            row.append(InlineKeyboardButton(text=f"{mark} {short}", callback_data=f"mtw:{wid}"))
        rows.append(row)

    size_row = [
        InlineKeyboardButton(
            text=f"{'• ' if size_mb == s else ''}{s} MiB",
            callback_data=f"mts:{s}",
        )
        for s in (50, 100, 250, 500)
    ]
    rows.append(size_row)
    rows.append([
        InlineKeyboardButton(
            text=f"{'• ' if size_mb == 1000 else ''}1000 MiB",
            callback_data="mts:1000",
        ),
        InlineKeyboardButton(
            text=f"{'• ' if rounds == 1 else ''}1x",
            callback_data="mtr:1",
        ),
        InlineKeyboardButton(
            text=f"{'• ' if rounds == 2 else ''}2x",
            callback_data="mtr:2",
        ),
    ])
    rows.append([
        InlineKeyboardButton(text="🎛 Tune Kurigram", callback_data="mtp:kurigram_tune"),
        InlineKeyboardButton(text="🎛 Tune FastTelethon", callback_data="mtp:ft_tune"),
    ])
    rows.append([
        InlineKeyboardButton(text="🔗 Use t.me Link", callback_data="mtp:link"),
        InlineKeyboardButton(text="▶️ Start Bench", callback_data="mtp:start"),
    ])
    rows.append([
        InlineKeyboardButton(text="⬅️ Menu", callback_data="menu:home"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def http_urls_kb(urls: tuple[str, ...]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for idx, url in enumerate(urls):
        host = urlparse(url).netloc or url[:28]
        rows.append([InlineKeyboardButton(text=f"🔗 {host} (#{idx + 1})", callback_data=f"htu:{idx}")])
    rows.append([InlineKeyboardButton(text="✏️ Custom URL / .m3u8", callback_data="htu:custom")])
    rows.append([InlineKeyboardButton(text="⬅️ Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def http_conn_kb(selected_conn: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"{'• ' if selected_conn == c else ''}{c} conn",
                callback_data=f"htc:{c}",
            )
            for c in (4, 8, 16)
        ],
        [
            InlineKeyboardButton(text="▶️ Start HTTP Bench", callback_data="htc:start"),
            InlineKeyboardButton(text="⬅️ Back", callback_data="menu:http"),
        ],
    ])


def running_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛑 Cancel Run", callback_data="run:cancel")],
    ])


def results_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📁 Export JSON/CSV", callback_data="menu:export"),
            InlineKeyboardButton(text="🏠 Menu", callback_data="menu:home"),
        ],
    ])
