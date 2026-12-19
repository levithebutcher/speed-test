"""
workers/miniproto_worker.py — Standalone benchmark worker for miniproto (Python >= 3.13).

Uses disk-to-disk download/upload matching tglib-bench's miniproto API and polls
output file growth for basic progress/stability sampling.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    TransferSampler,
    detect_crypto_backend,
    emit_event,
    load_job_config,
    parse_message_link,
    read_cached_session,
    write_cached_session,
    write_result,
)


async def _poll_file_growth(path: Path, sampler: TransferSampler, total: int, stop: asyncio.Event) -> None:
    while not stop.is_set():
        size = path.stat().st_size if path.is_file() else 0
        sampler.update(size, total)
        try:
            await asyncio.wait_for(stop.wait(), timeout=sampler.sample_interval)
        except asyncio.TimeoutError:
            pass


async def _resolve_destination(app: Any, chat_id: int, Peer: Any, functions: Any, types: Any) -> Any:
    if not (await app.get_me()).is_bot:
        return chat_id
    if chat_id > 0:
        return Peer(id=chat_id, kind="user", access_hash=0)
    if chat_id < -1_000_000_000_000:
        channel_id = -chat_id - 1_000_000_000_000
        info = await app.invoke(
            functions.ChannelsGetChannels(id=(types.InputChannel(channel_id=channel_id, access_hash=0),))
        )
        channel = next(
            (c for c in info.chats if isinstance(c, types.Channel) and c.id == channel_id),
            None,
        )
        if channel is None or channel.access_hash is None or channel.left or channel.min:
            raise ValueError("Upload destination did not resolve to a joined channel/supergroup.")
        return Peer(id=channel.id, kind="channel", access_hash=channel.access_hash)
    return Peer(id=-chat_id, kind="chat")


async def _run_benchmark(cfg: dict[str, Any]) -> dict[str, Any]:
    from miniproto import Client, ClientConfig, InMemorySessionStorage, Peer  # type: ignore
    from miniproto.peers import input_channel_from_peer  # type: ignore
    from miniproto.raw import functions, types  # type: ignore

    lib_version = version("miniproto")
    api_id = int(os.environ["API_ID"])
    api_hash = os.environ["API_HASH"]
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    env_session = os.getenv("USER_SESSION_STRING", "").strip()
    session_cache = Path(cfg["session_cache"]) if cfg.get("session_cache") else None
    session_str = env_session or read_cached_session(session_cache)

    crypto_backend = detect_crypto_backend()
    emit_event(
        "start",
        worker_id=cfg["worker_id"],
        lib_version=lib_version,
        crypto_backend=crypto_backend,
        uvloop=True,
    )

    result: dict[str, Any] = {
        "worker_id": cfg["worker_id"],
        "label": cfg.get("label", cfg["worker_id"]),
        "lib_version": lib_version,
        "crypto_backend": crypto_backend,
        "uvloop": True,
        "dc_id": None,
        "params": cfg.get("params") or {},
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

    app = Client(
        ClientConfig(
            api_id=api_id,
            api_hash=api_hash,
            session_storage=InMemorySessionStorage(),
            flood_sleep_threshold=60,
        )
    )
    if session_str:
        await app.import_session_string(session_str)

    try:
        async with app:
            if not session_str:
                if not bot_token:
                    raise RuntimeError("No cached session or BOT_TOKEN provided.")
                await app.sign_in_bot(bot_token)
                if session_cache is not None:
                    write_cached_session(session_cache, await app.export_session_string())

            destination = await _resolve_destination(app, chat_id, Peer, functions, types)

            async def fetch_message(msg_chat: int | str, msg_id: int) -> Any:
                peer = await app.resolve_peer(msg_chat)
                ids = (types.InputMessageID(id=msg_id),)
                if peer.kind == "channel":
                    req = functions.ChannelsGetMessages(channel=input_channel_from_peer(peer), id=ids)
                else:
                    req = functions.MessagesGetMessages(id=ids)
                res = await app.invoke(req)
                msg = next(
                    (m for m in res.messages if isinstance(m, types.Message) and m.id == msg_id),
                    None,
                )
                if msg is None or not isinstance(msg.media, types.MessageMediaDocument):
                    raise RuntimeError("Message not found or does not contain a document.")
                return msg

            async def do_download(msg: Any) -> dict[str, Any]:
                size = int(msg.media.document.size)
                sampler = TransferSampler("download", size, sample_interval)
                stop = asyncio.Event()
                poller = asyncio.create_task(_poll_file_growth(dl_path, sampler, size, stop))
                try:
                    dl_path.unlink(missing_ok=True)
                    emit_event("phase", direction="download", total=size)
                    info = await app.download_media(msg, dl_path)
                    actual = int(getattr(info, "bytes_downloaded", 0) or (dl_path.stat().st_size if dl_path.is_file() else 0))
                    if size > 0 and actual != size:
                        raise IOError(f"Size mismatch: got {actual}, expected {size}")
                    raw = sampler.finish(actual)
                    raw["success"] = True
                    raw["error"] = None
                    return raw
                except Exception as exc:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"{type(exc).__name__}: {exc}"
                    return raw
                finally:
                    stop.set()
                    await poller

            async def do_upload(path: Path) -> tuple[dict[str, Any], Any]:
                size = path.stat().st_size
                sampler = TransferSampler("upload", size, sample_interval)
                try:
                    emit_event("phase", direction="upload", total=size)
                    sent = await app.send_file(destination, path, force_file=True)
                    raw = sampler.finish(size)
                    raw["success"] = True
                    raw["error"] = None
                    return raw, sent
                except Exception as exc:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"{type(exc).__name__}: {exc}"
                    return raw, None

            if mode == "message_link":
                src_chat, src_msg_id = parse_message_link(cfg["message_link"])
                src_msg = await fetch_message(src_chat, src_msg_id)
                result["download"] = await do_download(src_msg)
                if result["download"]["success"] and dl_path.is_file():
                    ul_res, _ = await do_upload(dl_path)
                    result["upload"] = ul_res
            else:
                seed_path = Path(cfg["seed_path"])
                ul_res, sent = await do_upload(seed_path)
                result["upload"] = ul_res
                sent_id = getattr(sent, "id", None)
                result["uploaded_message_id"] = sent_id
                shared_chat = cfg.get("shared_chat_id")
                shared_msg = cfg.get("shared_msg_id")
                if shared_chat and shared_msg:
                    target = await fetch_message(int(shared_chat), int(shared_msg))
                    result["download"] = await do_download(target)
                elif sent_id:
                    target = await fetch_message(chat_id, int(sent_id))
                    result["download"] = await do_download(target)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        dl_path.unlink(missing_ok=True)

    return result


def main() -> int:
    from miniproto import event_loop  # type: ignore

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    cfg = load_job_config(args.config)
    start = time.monotonic()
    data = event_loop.run(_run_benchmark(cfg))
    data["wall_sec"] = round(time.monotonic() - start, 3)
    write_result(Path(args.output), data)
    emit_event("done", worker_id=cfg["worker_id"], error=data.get("error"))
    return 0 if data.get("error") is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
