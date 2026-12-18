"""
keyboards.py — Inline keyboards for the bot.

Sab buttons yahan define hain. Callback data format:
    "engine:wget"        -> engine selection
    "conn:16"            -> aria2c connections
    "confirm:start"      -> test shuru karo
    "confirm:cancel"     -> cancel karo
    "url:<index>"        -> TEST_URLS se ek URL choose karo
    "menu:test"          -> naya test
    "menu:status"        -> current status
    "menu:help"          -> help
"""

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import TEST_URLS


# ---------------------------------------------------------------
# Main menu (start / help ke saath)
# ---------------------------------------------------------------
def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🚀 Naya Test", callback_data="menu:test"),
            InlineKeyboardButton("📊 Status", callback_data="menu:status"),
        ],
        [
            InlineKeyboardButton("❓ Help", callback_data="menu:help"),
        ],
    ])


# ---------------------------------------------------------------
# URL selection — predefined TEST_URLS + custom
# ---------------------------------------------------------------
def url_keyboard() -> InlineKeyboardMarkup:
    """Predefined test URLs ke buttons + custom URL ka option."""
    rows = []
    for i, url in enumerate(TEST_URLS):
        # Button pe short label — hostname dikhao
        host = url.split("/")[2] if "://" in url else url[:30]
        rows.append([
            InlineKeyboardButton(f"🔗 {host}", callback_data=f"url:{i}")
        ])
    rows.append([
        InlineKeyboardButton("✏️ Custom URL bhejo", callback_data="url:custom")
    ])
    rows.append([
        InlineKeyboardButton("❌ Cancel", callback_data="confirm:cancel")
    ])
    return InlineKeyboardMarkup(rows)


# ---------------------------------------------------------------
# Engine selection
# ---------------------------------------------------------------
def engine_keyboard() -> InlineKeyboardMarkup:
    """Download engine choose karo."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("wget (1 conn)", callback_data="engine:wget"),
            InlineKeyboardButton("curl (1 conn)", callback_data="engine:curl"),
        ],
        [
            InlineKeyboardButton("aria2c (multi-conn)", callback_data="engine:aria2c"),
        ],
        [
            InlineKeyboardButton("⚡ Sab test karo (recommended)", callback_data="engine:all"),
        ],
        [
            InlineKeyboardButton("❌ Cancel", callback_data="confirm:cancel"),
        ],
    ])


# ---------------------------------------------------------------
# aria2c connections selection
# ---------------------------------------------------------------
def connections_keyboard() -> InlineKeyboardMarkup:
    """aria2c ke liye connections count choose karo."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("4", callback_data="conn:4"),
            InlineKeyboardButton("8", callback_data="conn:8"),
            InlineKeyboardButton("16", callback_data="conn:16"),
            InlineKeyboardButton("32", callback_data="conn:32"),
        ],
        [
            InlineKeyboardButton("⬅️ Back", callback_data="engine:back"),
            InlineKeyboardButton("❌ Cancel", callback_data="confirm:cancel"),
        ],
    ])


# ---------------------------------------------------------------
# Confirm / Cancel
# ---------------------------------------------------------------
def confirm_keyboard() -> InlineKeyboardMarkup:
    """Test plan confirm karo."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("▶️ Start Test", callback_data="confirm:start"),
            InlineKeyboardButton("❌ Cancel", callback_data="confirm:cancel"),
        ],
    ])


# ---------------------------------------------------------------
# Running state — sirf cancel button
# ---------------------------------------------------------------
def running_keyboard() -> InlineKeyboardMarkup:
    """Test chalte waqt sirf cancel dikhao."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛑 Cancel Test", callback_data="confirm:cancel")],
    ])


# ---------------------------------------------------------------
# Result ke baad — naya test ya menu
# ---------------------------------------------------------------
def result_keyboard() -> InlineKeyboardMarkup:
    """Result ke baad options."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔁 Dobara Test", callback_data="menu:test"),
            InlineKeyboardButton("🏠 Menu", callback_data="menu:help"),
        ],
    ])


# ---------------------------------------------------------------
# Cancel confirmation (agar test chal raha hai)
# ---------------------------------------------------------------
def cancel_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Haan, cancel karo", callback_data="confirm:cancel_yes"),
            InlineKeyboardButton("⬅️ Nahi, chalta rahe", callback_data="confirm:cancel_no"),
        ],
    ])