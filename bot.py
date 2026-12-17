from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Mapping

import aiohttp
from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.errors import RPCError

from vidara import (
    MAX_LEECH_MIB,
    VidaraError,
    create_leech_directory,
    download_vidara_video,
    resolve_vidara_video,
)


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

MIN_TEST_MIB = 1
MAX_TEST_MIB = 45
MAX_RUNS = 3
MIB = 1024 * 1024
logger = logging.getLogger("telegram-upload-bench")


@dataclass(frozen=True)
class Config:
    bot_token: str
    api_id: int
    api_hash: str
    admin_user_id: int
    bot_api_base_url: str


@dataclass(frozen=True)
class UploadResult:
    mode: str
    run: int
    size_bytes: int
    duration_seconds: float | None
    error: str | None

    @property
    def speed_mib_s(self) -> float | None:
        if self.duration_seconds is None or self.duration_seconds <= 0:
            return None
        return self.size_bytes / self.duration_seconds / MIB


class UploadFailed(RuntimeError):
    pass


def load_config(environ: Mapping[str, str] | None = None) -> Config:
    values = os.environ if environ is None else environ

    def required(name: str) -> str:
        value = values.get(name, "").strip()
        if not value:
            raise ValueError(f"{name} must be set in the environment or .env file")
        return value

    try:
        api_id = int(required("API_ID"))
        admin_user_id = int(required("ADMIN_USER_ID"))
    except ValueError as exc:
        if str(exc).startswith(("API_ID", "ADMIN_USER_ID")):
            raise
        raise ValueError("API_ID and ADMIN_USER_ID must be integers") from exc

    if api_id <= 0 or admin_user_id <= 0:
        raise ValueError("API_ID and ADMIN_USER_ID must be positive integers")

    return Config(
        bot_token=required("BOT_TOKEN"),
        api_id=api_id,
        api_hash=required("API_HASH"),
        admin_user_id=admin_user_id,
        bot_api_base_url=values.get(
            "BOT_API_BASE_URL", "https://api.telegram.org"
        ).strip().rstrip("/"),
    )


def parse_bench_command(text: str) -> tuple[int, int]:
    parts = text.strip().split()
    if not parts or parts[0].split("@", 1)[0].lower() != "/bench":
        raise ValueError("Usage: /bench <size-MiB> [runs]")
    if len(parts) not in (2, 3):
        raise ValueError("Usage: /bench <size-MiB> [runs]")

    try:
        size_mib = int(parts[1])
        runs = int(parts[2]) if len(parts) == 3 else 1
    except ValueError as exc:
        raise ValueError("Size and runs must be whole numbers") from exc

    if not MIN_TEST_MIB <= size_mib <= MAX_TEST_MIB:
        raise ValueError(f"Size must be between {MIN_TEST_MIB} and {MAX_TEST_MIB} MiB")
    if not 1 <= runs <= MAX_RUNS:
        raise ValueError(f"Runs must be between 1 and {MAX_RUNS}")
    return size_mib, runs


def create_test_file(size_mib: int) -> Path:
    if not MIN_TEST_MIB <= size_mib <= MAX_TEST_MIB:
        raise ValueError(f"Size must be between {MIN_TEST_MIB} and {MAX_TEST_MIB} MiB")

    temp_dir = ROOT / ".tmp"
    temp_dir.mkdir(exist_ok=True)
    descriptor, file_name = tempfile.mkstemp(
        prefix="upload-benchmark-",
        suffix=".bin",
        dir=temp_dir,
    )
    file_path = Path(file_name)
    try:
        remaining = size_mib * MIB
        with os.fdopen(descriptor, "wb") as output:
            while remaining:
                block = secrets.token_bytes(min(MIB, remaining))
                output.write(block)
                remaining -= len(block)
    except Exception:
        file_path.unlink(missing_ok=True)
        raise
    return file_path


def _safe_error(error: Exception, secrets_to_redact: tuple[str, ...]) -> str:
    if isinstance(error, aiohttp.ClientError):
        message = f"HTTP/network error ({type(error).__name__})"
    else:
        message = str(error) or type(error).__name__
    for secret in secrets_to_redact:
        if secret:
            message = message.replace(secret, "[redacted]")
    message = re.sub(r"https?://\S+", "[URL]", message)
    return message[:240]


def format_report(size_mib: int, runs: int, results: list[UploadResult]) -> str:
    lines = [
        f"Upload benchmark: {size_mib} MiB, {runs} run(s)",
        "Each successful result is the time to send one file.",
    ]

    for mode in ("Bot API", "MTProto"):
        mode_results = [result for result in results if result.mode == mode]
        speeds = [result.speed_mib_s for result in mode_results if result.speed_mib_s]
        if speeds:
            lines.append(
                f"{mode}: median {median(speeds):.2f} MiB/s "
                f"({len(speeds)}/{runs} successful)"
            )
        else:
            lines.append(f"{mode}: no successful uploads")

        for result in mode_results:
            if result.error:
                lines.append(f"  Run {result.run}: failed — {result.error}")
            elif result.speed_mib_s is not None:
                lines.append(
                    f"  Run {result.run}: {result.speed_mib_s:.2f} MiB/s "
                    f"({result.duration_seconds:.2f}s)"
                )
    return "\n".join(lines)


class UploadBenchmark:
    def __init__(
        self,
        config: Config,
        client: TelegramClient,
        http: aiohttp.ClientSession,
    ) -> None:
        self.config = config
        self.client = client
        self.http = http
        self.lock = asyncio.Lock()
        self.redact_values = (config.bot_token, config.api_hash)

    async def upload_with_bot_api(self, chat_id: int, file_path: Path) -> None:
        url = (
            f"{self.config.bot_api_base_url}/bot"
            f"{self.config.bot_token}/sendDocument"
        )
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        with file_path.open("rb") as file_handle:
            form.add_field(
                "document",
                file_handle,
                filename=file_path.name,
                content_type="application/octet-stream",
            )
            async with self.http.post(url, data=form) as response:
                try:
                    payload = await response.json(content_type=None)
                except ValueError as exc:
                    raise UploadFailed(
                        f"Bot API returned a non-JSON response (HTTP {response.status})"
                    ) from exc

        if response.status >= 400 or not isinstance(payload, dict) or not payload.get("ok"):
            description = (
                payload.get("description", f"HTTP {response.status}")
                if isinstance(payload, dict)
                else f"HTTP {response.status}"
            )
            raise UploadFailed(f"Bot API rejected upload: {description}")

    async def upload_with_mtproto(self, chat_id: int, file_path: Path) -> None:
        await self.client.send_file(
            chat_id,
            str(file_path),
            force_document=True,
            caption="Upload benchmark via MTProto",
        )

    async def measure(
        self,
        mode: str,
        run: int,
        size_bytes: int,
        upload,
    ) -> UploadResult:
        started = time.monotonic()
        try:
            await upload()
        except Exception as exc:
            message = _safe_error(exc, self.redact_values)
            logger.warning("%s run %s failed: %s", mode, run, message)
            return UploadResult(mode, run, size_bytes, None, message)
        return UploadResult(mode, run, size_bytes, time.monotonic() - started, None)

    async def run(self, event, size_mib: int, runs: int) -> None:
        if self.lock.locked():
            await event.respond("A benchmark is already running. Please wait.")
            return

        async with self.lock:
            await event.respond(
                f"Starting {runs} run(s) at {size_mib} MiB. "
                "Each run sends one file by each method."
            )
            file_path = create_test_file(size_mib)
            results: list[UploadResult] = []
            size_bytes = file_path.stat().st_size
            upload_modes = (
                ("Bot API", self.upload_with_bot_api),
                ("MTProto", self.upload_with_mtproto),
            )

            try:
                for run_number in range(1, runs + 1):
                    modes = upload_modes if run_number % 2 else tuple(reversed(upload_modes))
                    for mode, uploader in modes:
                        result = await self.measure(
                            mode,
                            run_number,
                            size_bytes,
                            lambda uploader=uploader: uploader(event.chat_id, file_path),
                        )
                        results.append(result)
            finally:
                file_path.unlink(missing_ok=True)

            await event.respond(format_report(size_mib, runs, results))

    async def handle_message(self, event) -> None:
        if not event.is_private or event.sender_id != self.config.admin_user_id:
            return

        text = event.raw_text.strip()
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower() if text else ""
        if command in ("/start", "/help"):
            await event.respond(
                "Private Telegram upload benchmark.\n"
                "Use /bench <size-MiB> [runs]\n"
                "Example: /bench 10 3\n"
                f"Allowed size: {MIN_TEST_MIB}-{MAX_TEST_MIB} MiB; "
                f"runs: 1-{MAX_RUNS}.\n"
                "For your own or authorized videos, use /leech <vidara.to link> "
                f"(maximum {MAX_LEECH_MIB} MiB)."
            )
            return
        if command == "/leech":
            parts = text.split(maxsplit=1)
            if len(parts) != 2:
                await event.respond("Usage: /leech <vidara.to video link>")
                return
            await self.leech(event, parts[1])
            return
        if command != "/bench":
            return

        try:
            size_mib, runs = parse_bench_command(text)
        except ValueError as exc:
            await event.respond(str(exc))
            return

        await self.run(event, size_mib, runs)

    async def leech(self, event, page_url: str) -> None:
        if self.lock.locked():
            await event.respond("Another transfer or benchmark is running. Please wait.")
            return

        async with self.lock:
            status = await event.respond("Checking Vidara link...")
            try:
                video = await resolve_vidara_video(self.http, page_url)
                await status.edit(
                    f"Downloading {video.title[:120]} "
                    f"(limit {MAX_LEECH_MIB} MiB)..."
                )
                with create_leech_directory() as temp_dir:
                    file_path = await download_vidara_video(
                        video.stream_url,
                        Path(temp_dir),
                    )
                    size_mib = file_path.stat().st_size / MIB
                    await status.edit(
                        f"Downloaded {size_mib:.1f} MiB. Uploading to Telegram..."
                    )
                    await self.client.send_file(
                        event.chat_id,
                        str(file_path),
                        force_document=True,
                        caption=video.title[:900],
                        parse_mode=None,
                    )
                await status.edit(
                    f"Uploaded {video.title[:120]} ({size_mib:.1f} MiB)."
                )
            except VidaraError as exc:
                await status.edit(f"Leech failed: {exc}")
            except (RPCError, OSError, asyncio.TimeoutError, ValueError) as exc:
                message = _safe_error(exc, self.redact_values)
                logger.error("Vidara transfer failed: %s", message)
                await status.edit(
                    f"Transfer failed: {message}"
                )


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = load_config()
    client = TelegramClient(
        str(ROOT / ".telegram-upload-bench"),
        config.api_id,
        config.api_hash,
    )
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=600)

    async with aiohttp.ClientSession(timeout=timeout) as http:
        benchmark = UploadBenchmark(config, client, http)
        client.add_event_handler(
            benchmark.handle_message,
            events.NewMessage(incoming=True),
        )
        await client.start(bot_token=config.bot_token)
        me = await client.get_me()
        if not me or not me.bot:
            raise RuntimeError("The configured Telegram account is not a bot")
        logger.info("Benchmark bot started as @%s", me.username or me.id)
        try:
            await client.run_until_disconnected()
        finally:
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
