"""
bench/config.py — Safe, side-effect-free environment configuration loader.

Never calls sys.exit() or creates directories on import, so tests and CLI tools
can load/validate settings cleanly.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_HTTP_TEST_URLS: tuple[str, ...] = (
    "https://speed.cloudflare.com/__down?bytes=104857600",
    "https://sgp.download.datapacket.com/100mb.bin",
    "https://lg.liquidweb.com/static/files/100mb.bin",
)


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


def _parse_int(name: str, default: Optional[int] = None, required: bool = False) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        if required or default is None:
            raise ConfigError(f"{name} is missing. Check your .env file or environment.")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}.") from exc


def _parse_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}.") from exc


def _parse_id_list(raw: str) -> tuple[int, ...]:
    ids: list[int] = []
    for item in raw.replace(";", ",").split(","):
        token = item.strip()
        if not token:
            continue
        try:
            ids.append(int(token))
        except ValueError as exc:
            raise ConfigError(f"ALLOWED_USERS contains non-numeric ID: {token!r}.") from exc
    return tuple(ids)


def _parse_chat_id(raw: str, fallback: int) -> int:
    token = raw.strip().strip("\"'")
    if not token:
        return fallback
    try:
        return int(token)
    except ValueError as exc:
        raise ConfigError(f"BENCH_CHAT_ID must be a numeric chat ID, got {token!r}.") from exc


def _parse_urls(raw: str) -> tuple[str, ...]:
    if not raw.strip():
        return DEFAULT_HTTP_TEST_URLS
    urls = [u.strip() for u in raw.split(",") if u.strip()]
    return tuple(urls) if urls else DEFAULT_HTTP_TEST_URLS


def _default_work_dir() -> Path:
    if os.name == "nt":
        return Path(tempfile.gettempdir()) / "tg_speed_bench"
    return Path("/tmp/tg_speed_bench")


def find_env_file(candidates: Optional[Iterable[Path]] = None) -> Optional[Path]:
    search = list(candidates) if candidates is not None else [
        ROOT_DIR / ".env",
        Path.cwd() / ".env",
        Path("/content/speed-test/.env"),
    ]
    for path in search:
        if path.is_file():
            return path
    return None


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    bot_token: str
    admin_id: int
    allowed_users: frozenset[int]
    bench_chat_id: int
    message_link: str = ""
    user_session_string: str = ""
    telegram_dc_id: int = 5
    work_dir: Path = field(default_factory=_default_work_dir)
    venvs_dir: Path = field(default_factory=lambda: ROOT_DIR / "venvs")
    results_dir: Path = field(default_factory=lambda: ROOT_DIR / "results")
    sessions_dir: Path = field(default_factory=lambda: ROOT_DIR / "runs" / "sessions")
    default_file_size_mb: int = 100
    max_file_size_mb: int = 1950
    min_free_disk_gb: float = 2.5
    transfer_timeout_sec: int = 900
    download_timeout_sec: int = 600
    progress_edit_interval: float = 4.0
    sample_interval_sec: float = 1.0
    bench_rounds: int = 1
    http_test_urls: tuple[str, ...] = DEFAULT_HTTP_TEST_URLS
    default_aria2_connections: int = 16
    aria2_rpc_port: int = 6800
    local_bot_api_url: str = ""

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    def is_allowed(self, user_id: Optional[int]) -> bool:
        if user_id is None:
            return False
        return user_id in self.allowed_users

    def ensure_dirs(self) -> None:
        for path in (self.work_dir, self.venvs_dir, self.results_dir, self.sessions_dir):
            path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.sessions_dir, 0o700)
        except OSError:
            pass

    def masked_summary(self) -> str:
        token_hint = f"{self.bot_token[:6]}...{self.bot_token[-4:]}" if len(self.bot_token) > 12 else "***"
        return (
            f"api_id={self.api_id} | admin_id={self.admin_id} | "
            f"bench_chat_id={self.bench_chat_id} | allowed={len(self.allowed_users)} | "
            f"dc={self.telegram_dc_id or 'default'} | token={token_hint} | "
            f"default_size={self.default_file_size_mb}MiB | max={self.max_file_size_mb}MiB"
        )


def load_settings(
    env_file: Optional[Path] = None,
    *,
    require_bot_token: bool = True,
    override_env: bool = False,
) -> Settings:
    """Load and validate Settings from .env + process environment."""
    target_env = env_file if env_file is not None else find_env_file()
    if target_env and target_env.is_file():
        load_dotenv(target_env, override=override_env)

    api_id = _parse_int("API_ID", required=True)
    api_hash = os.getenv("API_HASH", "").strip()
    if not api_hash:
        raise ConfigError("API_HASH is missing. Check your .env file or environment.")

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_bot_token and not bot_token:
        raise ConfigError("BOT_TOKEN is missing. Check your .env file or environment.")

    admin_raw = os.getenv("ADMIN_ID", "").strip() or os.getenv("OWNER_ID", "").strip()
    if not admin_raw:
        raise ConfigError("ADMIN_ID (or OWNER_ID) is missing. Check your .env file or environment.")
    try:
        admin_id = int(admin_raw)
    except ValueError as exc:
        raise ConfigError(f"ADMIN_ID/OWNER_ID must be an integer, got {admin_raw!r}.") from exc

    extra_allowed = _parse_id_list(os.getenv("ALLOWED_USERS", ""))
    allowed_users = frozenset(extra_allowed) | {admin_id}
    bench_chat_id = _parse_chat_id(os.getenv("BENCH_CHAT_ID", ""), fallback=admin_id)

    raw_work = os.getenv("WORK_DIR", "").strip() or os.getenv("TEMP_DIR", "").strip()
    work_dir = Path(raw_work) if raw_work else _default_work_dir()
    if os.name == "nt" and str(work_dir).startswith("/tmp/"):
        # Avoid dumping folders directly at C:\tmp on Windows when reusing a Colab .env
        work_dir = _default_work_dir()

    venvs_dir = Path(os.getenv("VENVS_DIR", "").strip() or (ROOT_DIR / "venvs"))
    results_dir = Path(os.getenv("RESULTS_DIR", "").strip() or (ROOT_DIR / "results"))
    if not venvs_dir.is_absolute():
        venvs_dir = ROOT_DIR / venvs_dir
    if not results_dir.is_absolute():
        results_dir = ROOT_DIR / results_dir

    default_mb = max(1, _parse_int("DEFAULT_FILE_SIZE_MB", default=100))
    max_mb = max(default_mb, min(4000, _parse_int("MAX_FILE_SIZE_MB", default=1950)))
    aria2_conn = max(1, min(16, _parse_int("DEFAULT_ARIA2_CONNECTIONS", default=16)))
    rounds = max(1, min(5, _parse_int("BENCH_ROUNDS", default=1)))

    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        bot_token=bot_token,
        admin_id=admin_id,
        allowed_users=allowed_users,
        bench_chat_id=bench_chat_id,
        message_link=os.getenv("MESSAGE_LINK", "").strip(),
        user_session_string=os.getenv("USER_SESSION_STRING", "").strip().strip("\"'"),
        telegram_dc_id=_parse_int("TELEGRAM_DC_ID", default=5),
        work_dir=work_dir,
        venvs_dir=venvs_dir,
        results_dir=results_dir,
        sessions_dir=ROOT_DIR / "runs" / "sessions",
        default_file_size_mb=default_mb,
        max_file_size_mb=max_mb,
        min_free_disk_gb=max(0.5, _parse_float("MIN_FREE_DISK_GB", default=2.5)),
        transfer_timeout_sec=max(30, _parse_int("TRANSFER_TIMEOUT_SEC", default=900)),
        download_timeout_sec=max(30, _parse_int("DOWNLOAD_TIMEOUT_SEC", default=600)),
        progress_edit_interval=max(2.0, _parse_float("PROGRESS_EDIT_INTERVAL", default=4.0)),
        sample_interval_sec=max(0.25, _parse_float("SAMPLE_INTERVAL_SEC", default=1.0)),
        bench_rounds=rounds,
        http_test_urls=_parse_urls(os.getenv("HTTP_TEST_URLS", "")),
        default_aria2_connections=aria2_conn,
        aria2_rpc_port=_parse_int("ARIA2_RPC_PORT", default=6800),
        local_bot_api_url=os.getenv("LOCAL_BOT_API_URL", "").strip(),
    )
