"""
state.py — Per-user session state machine.

Har user ke liye ek UserSession hota hai jo track karta hai:
- Abhi kaunsi state mein hai (IDLE, WAITING_LINK, ...)
- Test ke parameters (URL, engine, connections, target)
- Kya chal raha hai (RUNNING) ya nahi

In-memory dict — testing bot hai, database ki zarurat nahi.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# ---------------------------------------------------------------
# States
# ---------------------------------------------------------------
class State(str, Enum):
    IDLE = "idle"                    # Kuch nahi kar raha
    WAITING_LINK = "waiting_link"    # User se URL mang raha
    WAITING_ENGINE = "waiting_engine"  # Engine button ka wait
    WAITING_CONN = "waiting_conn"    # aria2c connections ka wait
    WAITING_CONFIRM = "waiting_confirm"  # Confirm button ka wait
    RUNNING = "running"              # Test chal raha hai
    DONE = "done"                    # Test complete
    ERROR = "error"                  # Kuch galat hua


# ---------------------------------------------------------------
# Session data
# ---------------------------------------------------------------
@dataclass
class UserSession:
    user_id: int
    state: State = State.IDLE

    # Test parameters
    url: Optional[str] = None
    engine: Optional[str] = None          # "wget" | "curl" | "aria2c" | "all"
    connections: int = 16                 # aria2c ke liye
    target: Optional[str] = None          # "telegram" | "both" (future)

    # Runtime info
    started_at: Optional[float] = None
    progress_message_id: Optional[int] = None
    cancel_requested: bool = False

    # Per-user lock — ek time pe ek hi test
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def reset(self) -> None:
        """Test ke baad session clean karo (lock ko chhod ke)."""
        self.state = State.IDLE
        self.url = None
        self.engine = None
        self.connections = 16
        self.target = None
        self.started_at = None
        self.progress_message_id = None
        self.cancel_requested = False


# ---------------------------------------------------------------
# Global session store
# ---------------------------------------------------------------
_sessions: dict[int, UserSession] = {}


def get_session(user_id: int) -> UserSession:
    """User ka session lo, agar nahi hai toh naya banao."""
    if user_id not in _sessions:
        _sessions[user_id] = UserSession(user_id=user_id)
    return _sessions[user_id]


def reset_session(user_id: int) -> None:
    """User ka session reset karo."""
    if user_id in _sessions:
        _sessions[user_id].reset()


def remove_session(user_id: int) -> None:
    """Session ko poora hata do (memory clean)."""
    _sessions.pop(user_id, None)


def all_sessions() -> dict[int, UserSession]:
    """Debug ke liye — sab active sessions."""
    return dict(_sessions)


# ---------------------------------------------------------------
# State transition helpers
# ---------------------------------------------------------------
def set_state(user_id: int, state: State) -> UserSession:
    """State badlo aur session return karo."""
    session = get_session(user_id)
    session.state = state
    return session


def is_busy(user_id: int) -> bool:
    """User ka koi test chal raha hai?"""
    session = get_session(user_id)
    return session.state == State.RUNNING


def can_start_test(user_id: int) -> bool:
    """Naya test shuru kar sakte hain? (busy nahi hona chahiye)"""
    return not is_busy(user_id)


def mark_cancelled(user_id: int) -> None:
    """Cancel request flag set karo — running loop isse check karega."""
    session = get_session(user_id)
    session.cancel_requested = True


def is_cancelled(user_id: int) -> bool:
    """Cancel request aaya hai?"""
    session = get_session(user_id)
    return session.cancel_requested


# ---------------------------------------------------------------
# Debug
# ---------------------------------------------------------------
def debug_dump() -> str:
    """Sab sessions ka summary — logs ke liye."""
    if not _sessions:
        return "No active sessions"
    lines = []
    for uid, s in _sessions.items():
        lines.append(
            f"user={uid} state={s.state.value} "
            f"url={(s.url or '-')[:40]} engine={s.engine or '-'} "
            f"cancel={s.cancel_requested}"
        )
    return "\n".join(lines)