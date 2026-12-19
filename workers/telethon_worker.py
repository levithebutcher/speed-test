"""
workers/telethon_worker.py — Standalone benchmark worker for Telethon.

Supports:
  - Sequential baseline (`BENCH_TELETHON_FAST=0`)
  - Clean disk-streaming FastTelethon parallel senders (`BENCH_TELETHON_FAST=1`)
    with configurable connection count, part_size_kb, FloodWaitError handling,
    proper sender cleanup in try/finally, and fair disk-to-disk I/O (no BytesIO RAM bias).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, BinaryIO, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    TransferSampler,
    detect_crypto_backend,
    emit_event,
    install_uvloop_if_enabled,
    load_job_config,
    parse_message_link,
    read_cached_session,
    run_async,
    write_cached_session,
    write_result,
)


class _ParallelSender:
    """Minimal, clean, disk-streaming parallel MTProto uploader/downloader for Telethon."""

    def __init__(self, client: Any, dc_id: Optional[int] = None) -> None:
        from telethon.network import MTProtoSender  # type: ignore

        self.client = client
        self.dc_id = dc_id or client.session.dc_id
        self.auth_key = None if (dc_id and client.session.dc_id != dc_id) else client.session.auth_key
        self._senders: list[Any] = []
        self._sender_cls = MTProtoSender

    async def _create_sender(self) -> Any:
        from telethon.tl.alltlobjects import LAYER  # type: ignore
        from telethon.tl.functions import InvokeWithLayerRequest  # type: ignore
        from telethon.tl.functions.auth import (  # type: ignore
            ExportAuthorizationRequest,
            ImportAuthorizationRequest,
        )

        dc = await self.client._get_dc(self.dc_id)
        sender = self._sender_cls(self.auth_key, loggers=self.client._log)
        await sender.connect(
            self.client._connection(
                dc.ip_address,
                dc.port,
                dc.id,
                loggers=self.client._log,
                proxy=self.client._proxy,
            )
        )
        if not self.auth_key:
            auth = await self.client(ExportAuthorizationRequest(self.dc_id))
            self.client._init_request.query = ImportAuthorizationRequest(id=auth.id, bytes=auth.bytes)
            await sender.send(InvokeWithLayerRequest(LAYER, self.client._init_request))
            self.auth_key = sender.auth_key
        return sender

    async def open_pool(self, count: int) -> list[Any]:
        # First sender must establish cross-DC auth before launching others concurrently.
        first = await self._create_sender()
        self._senders = [first]
        if count > 1:
            rest = await asyncio.gather(*(self._create_sender() for _ in range(1, count)))
            self._senders.extend(rest)
        return self._senders

    async def close(self) -> None:
        if not self._senders:
            return
        await asyncio.gather(*(s.disconnect() for s in self._senders), return_exceptions=True)
        self._senders.clear()


async def fast_download_to_disk(
    client: Any,
    document: Any,
    dest_path: Path,
    sampler: TransferSampler,
    *,
    connections: int = 16,
    part_size_kb: int = 512,
) -> int:
    from telethon import utils  # type: ignore
    from telethon.errors import FloodWaitError  # type: ignore
    from telethon.tl.functions.upload import GetFileRequest  # type: ignore

    file_size = int(document.size)
    dc_id, location = utils.get_input_location(document)
    part_size = int(part_size_kb) * 1024
    part_count = max(1, math.ceil(file_size / part_size))
    conn_count = max(1, min(int(connections), part_count))

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    pool = _ParallelSender(client, dc_id)
    downloaded_bytes = 0
    queue: asyncio.Queue[int] = asyncio.Queue()
    for idx in range(part_count):
        queue.put_nowait(idx)

    with open(dest_path, "wb") as out_f:
        if file_size > 0:
            out_f.truncate(file_size)
        try:
            senders = await pool.open_pool(conn_count)

            async def worker(sender: Any) -> None:
                nonlocal downloaded_bytes
                while True:
                    try:
                        part_idx = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    offset = part_idx * part_size
                    req = GetFileRequest(location=location, offset=offset, limit=part_size)
                    for attempt in range(1, 5):
                        try:
                            res = await client._call(sender, req)
                            data = res.bytes
                            # Safe under single-threaded asyncio loop (no await between seek & write)
                            out_f.seek(offset)
                            out_f.write(data)
                            downloaded_bytes += len(data)
                            sampler.update(downloaded_bytes, file_size)
                            break
                        except FloodWaitError as fw:
                            wait_s = float(getattr(fw, "seconds", 5) or 5)
                            sampler.record_flood_wait(wait_s)
                            if attempt == 4:
                                raise
                            await asyncio.sleep(wait_s + 1.0)
                        except Exception as exc:
                            sampler.record_retry(f"{type(exc).__name__}: {exc}")
                            if attempt == 4:
                                raise
                            await asyncio.sleep(1.5 * attempt)

            await asyncio.gather(*(worker(s) for s in senders))
        finally:
            await pool.close()

    return downloaded_bytes


async def fast_upload_from_disk(
    client: Any,
    file_path: Path,
    sampler: TransferSampler,
    *,
    connections: int = 16,
    part_size_kb: int = 512,
) -> Any:
    from telethon import helpers  # type: ignore
    from telethon.errors import FloodWaitError  # type: ignore
    from telethon.tl.functions.upload import (  # type: ignore
        SaveBigFilePartRequest,
        SaveFilePartRequest,
    )
    from telethon.tl.types import InputFile, InputFileBig  # type: ignore

    file_size = file_path.stat().st_size
    part_size = int(part_size_kb) * 1024
    part_count = max(1, math.ceil(file_size / part_size))
    is_big = file_size > 10 * 1024 * 1024
    conn_count = max(1, min(int(connections), part_count))
    file_id = helpers.generate_random_long()

    hash_md5 = hashlib.md5()
    if not is_big:
        with open(file_path, "rb") as fh:
            while True:
                blk = fh.read(1024 * 1024)
                if not blk:
                    break
                hash_md5.update(blk)

    pool = _ParallelSender(client)
    uploaded_bytes = 0
    queue: asyncio.Queue[int] = asyncio.Queue()
    for idx in range(part_count):
        queue.put_nowait(idx)

    with open(file_path, "rb") as in_f:
        try:
            senders = await pool.open_pool(conn_count)

            async def worker(sender: Any) -> None:
                nonlocal uploaded_bytes
                while True:
                    try:
                        part_idx = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    in_f.seek(part_idx * part_size)
                    chunk = in_f.read(part_size)
                    if is_big:
                        req = SaveBigFilePartRequest(file_id, part_idx, part_count, chunk)
                    else:
                        req = SaveFilePartRequest(file_id, part_idx, chunk)
                    for attempt in range(1, 5):
                        try:
                            await client._call(sender, req)
                            uploaded_bytes += len(chunk)
                            sampler.update(uploaded_bytes, file_size)
                            break
                        except FloodWaitError as fw:
                            wait_s = float(getattr(fw, "seconds", 5) or 5)
                            sampler.record_flood_wait(wait_s)
                            if attempt == 4:
                                raise
                            await asyncio.sleep(wait_s + 1.0)
                        except Exception as exc:
                            sampler.record_retry(f"{type(exc).__name__}: {exc}")
                            if attempt == 4:
                                raise
                            await asyncio.sleep(1.5 * attempt)

            await asyncio.gather(*(worker(s) for s in senders))
        finally:
            await pool.close()

    if is_big:
        return InputFileBig(file_id, part_count, file_path.name)
    return InputFile(file_id, part_count, file_path.name, hash_md5.hexdigest())


async def _run_benchmark(cfg: dict[str, Any]) -> dict[str, Any]:
    from telethon import TelegramClient, __version__  # type: ignore
    from telethon.errors import FloodWaitError  # type: ignore
    from telethon.sessions import StringSession  # type: ignore

    use_fast = os.getenv("BENCH_TELETHON_FAST", "1") == "1"
    params = cfg.get("params") or {}
    connections = int(params.get("connections", 16))
    part_size_kb = int(params.get("part_size_kb", 512))
    uvloop_active = bool(cfg.get("_uvloop_active", False))

    api_id = int(os.environ["API_ID"])
    api_hash = os.environ["API_HASH"]
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    env_session_str = os.getenv("USER_SESSION_STRING", "").strip()
    session_cache = Path(cfg["session_cache"]) if cfg.get("session_cache") else None
    session_str = env_session_str or read_cached_session(session_cache)

    client = TelegramClient(
        session=StringSession(session_str or None),
        api_id=api_id,
        api_hash=api_hash,
        flood_sleep_threshold=int(params.get("sleep_threshold", 60)),
        receive_updates=False,
    )

    crypto_backend = detect_crypto_backend()
    emit_event(
        "start",
        worker_id=cfg["worker_id"],
        lib_version=__version__,
        crypto_backend=crypto_backend,
        uvloop=uvloop_active,
        fast=use_fast,
    )

    result: dict[str, Any] = {
        "worker_id": cfg["worker_id"],
        "label": cfg.get("label", cfg["worker_id"]),
        "lib_version": __version__,
        "crypto_backend": crypto_backend,
        "uvloop": uvloop_active,
        "dc_id": None,
        "params": params,
        "round": cfg.get("round", 1),
        "upload": None,
        "download": None,
        "uploaded_message_id": None,
        "error": None,
    }

    work_dir = Path(cfg["work_dir"])
    work_dir.mkdir(parents=True, exist_ok=True)
    dl_path = work_dir / f"{cfg['worker_id']}_r{cfg.get('round', 1)}_dl.bin"
    chat_id = int(cfg["bench_chat_id"])
    mode = cfg.get("mode", "seed_file")
    sample_interval = float(cfg.get("sample_interval_sec", 1.0))
    delete_uploaded = bool(cfg.get("delete_uploaded", True))

    async def do_upload(file_path: Path) -> tuple[dict[str, Any], Any]:
        size = file_path.stat().st_size
        sampler = TransferSampler("upload", size, sample_interval)

        def on_progress(current: int, total: int) -> None:
            sampler.update(current, total)

        try:
            emit_event("phase", direction="upload", total=size, fast=use_fast)
            if use_fast:
                input_file = await fast_upload_from_disk(
                    client,
                    file_path,
                    sampler,
                    connections=connections,
                    part_size_kb=part_size_kb,
                )
                msg = await client.send_file(
                    entity=chat_id,
                    file=input_file,
                    caption=f"[bench] {cfg['worker_id']} r{cfg.get('round', 1)}",
                    force_document=True,
                )
            else:
                msg = await client.send_file(
                    entity=chat_id,
                    file=str(file_path),
                    caption=f"[bench] {cfg['worker_id']} r{cfg.get('round', 1)}",
                    force_document=True,
                    progress_callback=on_progress,
                )
            raw = sampler.finish(size)
            raw["success"] = True
            raw["error"] = None
            return raw, msg
        except FloodWaitError as fw:
            sampler.record_flood_wait(float(getattr(fw, "seconds", 0) or 0))
            raw = sampler.finish(0)
            raw["success"] = False
            raw["error"] = f"FloodWaitError: {fw}"
            return raw, None
        except Exception as exc:
            raw = sampler.finish(0)
            raw["success"] = False
            raw["error"] = f"{type(exc).__name__}: {exc}"
            return raw, None

    async def do_download(message: Any) -> dict[str, Any]:
        expected = int(getattr(message.file, "size", 0) or 0)
        sampler = TransferSampler("download", expected, sample_interval)

        def on_progress(current: int, total: int) -> None:
            sampler.update(current, total)

        dl_path.unlink(missing_ok=True)
        try:
            emit_event("phase", direction="download", total=expected, fast=use_fast)
            if use_fast and getattr(message, "document", None) is not None:
                actual = await fast_download_to_disk(
                    client,
                    message.document,
                    dl_path,
                    sampler,
                    connections=connections,
                    part_size_kb=part_size_kb,
                )
            else:
                saved = await message.download_media(file=str(dl_path), progress_callback=on_progress)
                saved_path = Path(saved) if saved else dl_path
                actual = saved_path.stat().st_size if saved_path.is_file() else 0
            if expected > 0 and actual != expected:
                raise IOError(f"Size mismatch: got {actual}, expected {expected}")
            if actual <= 0:
                raise IOError("Downloaded file is empty")
            raw = sampler.finish(actual)
            raw["success"] = True
            raw["error"] = None
            return raw
        except FloodWaitError as fw:
            sampler.record_flood_wait(float(getattr(fw, "seconds", 0) or 0))
            raw = sampler.finish(0)
            raw["success"] = False
            raw["error"] = f"FloodWaitError: {fw}"
            return raw
        except Exception as exc:
            raw = sampler.finish(0)
            raw["success"] = False
            raw["error"] = f"{type(exc).__name__}: {exc}"
            return raw

    try:
        emit_event("phase", direction="connect", dc=0)
        await asyncio.wait_for(client.connect(), timeout=60.0)
        if not await client.is_user_authorized():
            if not bot_token:
                raise RuntimeError("Session unauthorized and BOT_TOKEN not set.")
            await asyncio.wait_for(client.sign_in(bot_token=bot_token), timeout=60.0)
            if session_cache is not None:
                write_cached_session(session_cache, client.session.save())
        result["dc_id"] = getattr(client.session, "dc_id", None)

        if mode == "message_link":
            src_chat, src_msg_id = parse_message_link(cfg["message_link"])
            src_msg = await client.get_messages(entity=src_chat, ids=src_msg_id)
            if not src_msg or not src_msg.file:
                raise RuntimeError("Source message not found or has no downloadable file.")
            dl_res = await do_download(src_msg)
            result["download"] = dl_res
            if dl_res["success"] and dl_path.is_file():
                ul_res, sent_msg = await do_upload(dl_path)
                result["upload"] = ul_res
                if sent_msg is not None:
                    result["uploaded_message_id"] = sent_msg.id
                    if delete_uploaded:
                        await client.delete_messages(chat_id, sent_msg.id)
        else:
            seed_path = Path(cfg["seed_path"])
            if not seed_path.is_file():
                raise FileNotFoundError(f"Seed file missing: {seed_path}")
            ul_res, sent_msg = await do_upload(seed_path)
            result["upload"] = ul_res
            if sent_msg is not None:
                result["uploaded_message_id"] = sent_msg.id

            shared_chat_id = cfg.get("shared_chat_id")
            shared_msg_id = cfg.get("shared_msg_id")
            target_msg = None
            if shared_chat_id and shared_msg_id:
                target_msg = await client.get_messages(entity=int(shared_chat_id), ids=int(shared_msg_id))
            elif sent_msg is not None:
                target_msg = sent_msg

            if target_msg is not None:
                result["download"] = await do_download(target_msg)
            else:
                result["download"] = {
                    "direction": "download",
                    "success": False,
                    "size_bytes": 0,
                    "elapsed_sec": 0.0,
                    "error": "No uploaded message available to download",
                    "samples": [],
                }
            if sent_msg is not None and delete_uploaded and not cfg.get("keep_as_shared", False):
                try:
                    await client.delete_messages(chat_id, sent_msg.id)
                except Exception:
                    pass
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
        dl_path.unlink(missing_ok=True)

    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    cfg = load_job_config(args.config)
    uvloop_wanted = bool((cfg.get("params") or {}).get("uvloop", True))
    cfg["_uvloop_active"] = install_uvloop_if_enabled(uvloop_wanted)

    start = time.monotonic()
    data = run_async(_run_benchmark(cfg))
    data["wall_sec"] = round(time.monotonic() - start, 3)
    write_result(Path(args.output), data)
    emit_event("done", worker_id=cfg["worker_id"], error=data.get("error"))
    return 0 if data.get("error") is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
