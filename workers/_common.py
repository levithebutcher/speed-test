"""
workers/_common.py — Standalone utilities shared by isolated MTProto workers.

IMPORTANT: Must NOT import anything from `bench/` because each worker executes
inside its own isolated virtual environment containing only its Telegram library.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None  # type: ignore

EVENT_PREFIX = "@@BENCH@@ "


def emit_event(event: str, **payload: Any) -> None:
    """Emit a structured JSONL event on stdout for the parent runner."""
    record = {"event": event, "ts": round(time.time(), 3), **payload}
    sys.stdout.write(EVENT_PREFIX + json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def parse_message_link(link: str) -> tuple[int | str, int]:
    """
    Parse a Telegram message link into (chat_id_or_username, message_id).

    Supports:
      - https://t.me/c/1234567890/42
      - https://t.me/c/1234567890/99/42   (forum topic message)
      - https://t.me/channel_name/42
      - https://t.me/channel_name/99/42
    """
    parsed = urlparse(link.strip())
    if parsed.netloc.lower() not in {"t.me", "telegram.me", "telegram.dog", "www.t.me"}:
        raise ValueError(f"Unsupported Telegram link host: {parsed.netloc!r}")
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"Invalid Telegram message link: {link!r}")

    msg_part = parts[-1]
    if not msg_part.isdigit():
        raise ValueError(f"Invalid message ID in link: {link!r}")
    msg_id = int(msg_part)

    if parts[0] == "c":
        if len(parts) < 3 or not parts[1].isdigit():
            raise ValueError(f"Invalid private channel link: {link!r}")
        chat_id: int | str = int(f"-100{parts[1]}")
    else:
        chat_id = parts[0]
        if not re.fullmatch(r"[A-Za-z0-9_]{3,}", chat_id):
            raise ValueError(f"Invalid Telegram username in link: {link!r}")
    return chat_id, msg_id


def detect_crypto_backend() -> str:
    """Report which accelerated MTProto crypto C/Rust extensions are installed."""
    candidates = ("kuricrypt", "warpcrypto", "tgrcrypto", "tgcrypto", "cryptg")
    found = [name for name in candidates if importlib.util.find_spec(name) is not None]
    if found:
        return "+".join(found)
    return "pure-python (SLOW!)"


def read_cached_session(path: Optional[Path]) -> str:
    if not path or not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write_cached_session(path: Optional[Path], session_string: str) -> None:
    if not path or not session_string:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(session_string.strip(), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_result(path: Path, data: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_job_config(config_path: str) -> dict[str, Any]:
    return json.loads(Path(config_path).read_text(encoding="utf-8"))


def install_uvloop_if_enabled(enabled: bool) -> bool:
    if not enabled or sys.platform == "win32":
        return False
    try:
        import uvloop  # type: ignore

        uvloop.install()
        return True
    except Exception:
        return False


def run_async(coro) -> Any:
    """Python 3.10–3.14 safe event loop runner."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            pass
        loop.close()


class TransferSampler:
    """
    Monotonic throughput + stability sampler for one transfer direction.

    Records sample rows: [elapsed_sec, bytes_done, inst_mib_s, cpu_pct, ram_mb]
    """

    def __init__(self, direction: str, total_bytes: int, sample_interval_sec: float = 1.0) -> None:
        self.direction = direction
        self.total_bytes = max(0, int(total_bytes))
        self.sample_interval = max(0.25, float(sample_interval_sec))
        self._proc = psutil.Process(os.getpid()) if psutil is not None else None
        if self._proc is not None:
            try:
                self._proc.cpu_percent(interval=None)
            except Exception:
                self._proc = None

        self.started_at = time.monotonic()
        self.last_sample_at = self.started_at
        self.last_bytes = 0
        self.last_emit_at = 0.0
        self.ttfb_sec = 0.0
        self.flood_wait_count = 0
        self.flood_wait_sec = 0.0
        self.retries = 0
        self.samples: list[list[float]] = []

    def reset_clock(self) -> None:
        now = time.monotonic()
        self.started_at = now
        self.last_sample_at = now
        self.last_bytes = 0
        self.last_emit_at = 0.0
        self.ttfb_sec = 0.0
        self.samples.clear()

    def record_flood_wait(self, wait_seconds: float) -> None:
        self.flood_wait_count += 1
        self.flood_wait_sec += max(0.0, float(wait_seconds))
        emit_event(
            "flood_wait",
            direction=self.direction,
            wait_sec=round(wait_seconds, 2),
            count=self.flood_wait_count,
        )

    def record_retry(self, reason: str) -> None:
        self.retries += 1
        emit_event(
            "retry",
            direction=self.direction,
            retries=self.retries,
            reason=str(reason)[:200],
        )

    def _cpu_ram(self) -> tuple[float, float]:
        if self._proc is None:
            return 0.0, 0.0
        try:
            cpu = float(self._proc.cpu_percent(interval=None))
            ram_mb = float(self._proc.memory_info().rss) / (1024 * 1024)
            return round(cpu, 1), round(ram_mb, 1)
        except Exception:
            return 0.0, 0.0

    def update(self, current_bytes: int, total_bytes: Optional[int] = None, *, force: bool = False) -> None:
        if total_bytes and total_bytes > 0:
            self.total_bytes = int(total_bytes)
        now = time.monotonic()
        current_bytes = max(0, int(current_bytes))
        if self.ttfb_sec <= 0.0 and current_bytes > 0:
            self.ttfb_sec = now - self.started_at

        delta_t = now - self.last_sample_at
        if not force and delta_t < self.sample_interval:
            return
        if delta_t <= 0:
            return

        delta_b = max(0, current_bytes - self.last_bytes)
        inst_mib_s = (delta_b / (1024 * 1024)) / delta_t
        cpu_pct, ram_mb = self._cpu_ram()
        elapsed = now - self.started_at

        self.samples.append([
            round(elapsed, 3),
            current_bytes,
            round(inst_mib_s, 3),
            cpu_pct,
            ram_mb,
        ])
        self.last_sample_at = now
        self.last_bytes = current_bytes

        if force or (now - self.last_emit_at >= max(1.0, self.sample_interval)):
            self.last_emit_at = now
            emit_event(
                "progress",
                direction=self.direction,
                current=current_bytes,
                total=self.total_bytes,
                inst_mib_s=round(inst_mib_s, 2),
                elapsed_sec=round(elapsed, 2),
            )

    def finish(self, final_bytes: int) -> dict[str, Any]:
        elapsed = max(0.001, time.monotonic() - self.started_at)
        if final_bytes > self.last_bytes:
            self.update(final_bytes, force=True)
        return {
            "direction": self.direction,
            "size_bytes": final_bytes,
            "elapsed_sec": round(elapsed, 4),
            "ttfb_sec": round(self.ttfb_sec, 4),
            "flood_wait_count": self.flood_wait_count,
            "flood_wait_sec": round(self.flood_wait_sec, 2),
            "retries": self.retries,
            "samples": self.samples,
        }
