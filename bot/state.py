"""
bot/state.py — Per-user session state machine with locking and task tracking.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

from bench.workers_spec import DEFAULT_WORKER_ORDER


class State(str, Enum):
    IDLE = "idle"
    CONFIG_MTPROTO = "config_mtproto"
    WAITING_MESSAGE_LINK = "waiting_message_link"
    CONFIG_HTTP = "config_http"
    WAITING_HTTP_URL = "waiting_http_url"
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
    ERROR = "error"


@dataclass
class UserSession:
    user_id: int
    state: State = State.IDLE
    selected_workers: list[str] = field(default_factory=lambda: list(DEFAULT_WORKER_ORDER))
    size_mb: int = 100
    rounds: int = 1
    message_link: str = ""
    tuning_preset: Optional[str] = None
    http_url: str = ""
    http_connections: int = 16
    last_summary: str = ""
    last_json_path: Optional[Path] = None
    last_csv_path: Optional[Path] = None
    last_error: str = ""
    active_task: Optional[asyncio.Task] = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def is_running(self) -> bool:
        return self.state == State.RUNNING or (
            self.active_task is not None and not self.active_task.done()
        )

    def reset_for_new_run(self) -> None:
        self.cancel_event = asyncio.Event()
        self.last_error = ""

    def clear_wizard(self) -> None:
        if not self.is_running:
            self.state = State.IDLE
            self.tuning_preset = None
            self.message_link = ""


class SessionStore:
    def __init__(self, default_size_mb: int = 100, default_aria2_connections: int = 16) -> None:
        self._sessions: dict[int, UserSession] = {}
        self.default_size_mb = default_size_mb
        self.default_aria2_connections = default_aria2_connections

    def get(self, user_id: int) -> UserSession:
        session = self._sessions.get(user_id)
        if session is None:
            session = UserSession(
                user_id=user_id,
                size_mb=self.default_size_mb,
                http_connections=self.default_aria2_connections,
            )
            self._sessions[user_id] = session
        return session

    def all_sessions(self) -> dict[int, UserSession]:
        return dict(self._sessions)
