"""
workers/pyrogram_family.py — Standalone benchmark worker for Pyrogram-family forks.

Supports:
  - kurigram (kuricrypt or tgcrypto)
  - wzgram   (WarpCrypto + uvloop)
  - pyrogrammod (with optional use_experimental_download_boost=True)
  - hydrogram (hydrogram import namespace)

Secrets (API_ID, API_HASH, BOT_TOKEN, USER_SESSION_STRING) are read from env vars,
never passed on the command line.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure sibling `_common.py` is importable in isolated venvs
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

# Production DC addresses (for optional DC5 direct-init patch from timepaas-bot)
DC_ADDRESSES = {
    1: "149.154.175.53",
    2: "149.154.167.51",
    3: "149.154.175.100",
    4: "149.154.167.91",
    5: "91.108.56.165",
}


def _filter_kwargs(callable_obj: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        sig = inspect.signature(callable_obj)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            return kwargs
        return {k: v for k, v in kwargs.items() if k in sig.parameters}
    except Exception:
        return kwargs


def _build_auth(auth_cls: Any, app: Any, target_dc: int, dc_ip: str, port: int = 443) -> Any:
    """
    Instantiate Auth across all Pyrogram-family signatures:
      - Kurigram:  (client, dc_id, server_address, port, test_mode)
      - wzgram v3: (client, dc_id, test_mode, server_address=None, port=None)
      - Hydrogram: (client, dc_id, test_mode)
    """
    candidates = {
        "client": app,
        "dc_id": target_dc,
        "test_mode": False,
        "server_address": dc_ip,
        "port": port,
    }
    return auth_cls(**_filter_kwargs(auth_cls.__init__, candidates))


def _resolve_prod_dc_ip(tg_mod_name: str, target_dc: int) -> str:
    try:
        dc_mod = importlib.import_module(f"{tg_mod_name}.session.internals.data_center")
        prod = getattr(getattr(dc_mod, "DataCenter", None), "PROD", None)
        if isinstance(prod, dict) and target_dc in prod:
            return str(prod[target_dc])
    except Exception:
        pass
    return DC_ADDRESSES[target_dc]


def _patch_initial_dc(tg_mod_name: str, app: Any, target_dc: int) -> None:
    if target_dc not in DC_ADDRESSES or not hasattr(app, "load_session"):
        return
    orig_load_session = app.load_session

    async def custom_load_session() -> None:
        if not hasattr(app, "_state_marks"):
            app._state_marks = {}
        await app.storage.open()
        session_empty = any(
            [
                await app.storage.test_mode() is None,
                await app.storage.auth_key() is None,
                await app.storage.user_id() is None,
                await app.storage.is_bot() is None,
            ]
        )
        if session_empty:
            dc_ip = _resolve_prod_dc_ip(tg_mod_name, target_dc)
            auth_mod = importlib.import_module(f"{tg_mod_name}.session.auth")
            await app.storage.api_id(app.api_id)
            await app.storage.dc_id(target_dc)
            if hasattr(app.storage, "server_address"):
                await app.storage.server_address(dc_ip)
            if hasattr(app.storage, "port"):
                await app.storage.port(443)
            await app.storage.date(0)
            await app.storage.test_mode(False)
            auth = _build_auth(auth_mod.Auth, app, target_dc, dc_ip, 443)
            auth_key = await auth.create()
            await app.storage.auth_key(auth_key)
            await app.storage.user_id(None)
            await app.storage.is_bot(None)
        else:
            await orig_load_session()

    app.load_session = custom_load_session


async def _run_benchmark(cfg: dict[str, Any]) -> dict[str, Any]:
    lib_name = os.getenv("BENCH_LIB_NAME", "kurigram").strip().lower()
    mod_name = "hydrogram" if lib_name == "hydrogram" else "pyrogram"
    params = cfg.get("params") or {}
    uvloop_active = bool(cfg.get("_uvloop_active", False))

    tg = importlib.import_module(mod_name)
    errors_mod = importlib.import_module(f"{mod_name}.errors")
    Client = tg.Client
    lib_version = getattr(tg, "__version__", "unknown")
    FloodWait = getattr(errors_mod, "FloodWait", Exception)
    FloodPremiumWait = getattr(errors_mod, "FloodPremiumWait", FloodWait)

    api_id = int(os.environ["API_ID"])
    api_hash = os.environ["API_HASH"]
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    env_session_str = os.getenv("USER_SESSION_STRING", "").strip()
    target_dc = int(cfg.get("telegram_dc_id") or 0)

    session_cache = Path(cfg["session_cache"]) if cfg.get("session_cache") else None
    session_str = env_session_str or read_cached_session(session_cache)

    client_kwargs: dict[str, Any] = {
        "name": f"bench_{cfg['worker_id']}",
        "api_id": api_id,
        "api_hash": api_hash,
        "in_memory": True,
        "no_updates": True,
        # 0 lets our own handler catch, count, and log every FloodWait transparently.
        "sleep_threshold": int(params.get("sleep_threshold", 0)),
    }
    if "workers" in params:
        client_kwargs["workers"] = int(params["workers"])
    if "max_concurrent_transmissions" in params:
        client_kwargs["max_concurrent_transmissions"] = int(params["max_concurrent_transmissions"])

    if session_str:
        client_kwargs["session_string"] = session_str
    elif bot_token:
        client_kwargs["bot_token"] = bot_token
    else:
        raise RuntimeError("Neither USER_SESSION_STRING/cached session nor BOT_TOKEN provided.")

    app = Client(**_filter_kwargs(Client.__init__, client_kwargs))
    if not session_str and target_dc in DC_ADDRESSES:
        _patch_initial_dc(mod_name, app, target_dc)

    crypto_backend = detect_crypto_backend()
    emit_event(
        "start",
        worker_id=cfg["worker_id"],
        lib_version=lib_version,
        crypto_backend=crypto_backend,
        uvloop=uvloop_active,
    )

    result: dict[str, Any] = {
        "worker_id": cfg["worker_id"],
        "label": cfg.get("label", cfg["worker_id"]),
        "lib_version": lib_version,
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
    send_mode = str(params.get("send_mode", "document")).lower()
    use_dl_boost = bool(params.get("download_boost", False))
    delete_uploaded = bool(cfg.get("delete_uploaded", True))
    max_retries = 3

    async def do_upload(file_path: Path) -> tuple[dict[str, Any], Any]:
        size = file_path.stat().st_size
        sampler = TransferSampler("upload", size, sample_interval)

        def on_progress(current: int, total: int) -> None:
            sampler.update(current, total)

        for attempt in range(1, max_retries + 1):
            try:
                sampler.reset_clock()
                emit_event("phase", direction="upload", total=size, attempt=attempt)
                if send_mode == "video":
                    msg = await app.send_video(
                        chat_id=chat_id,
                        video=str(file_path),
                        caption=f"[bench] {cfg['worker_id']} r{cfg.get('round', 1)}",
                        supports_streaming=True,
                        progress=on_progress,
                    )
                else:
                    msg = await app.send_document(
                        chat_id=chat_id,
                        document=str(file_path),
                        caption=f"[bench] {cfg['worker_id']} r{cfg.get('round', 1)}",
                        force_document=True,
                        progress=on_progress,
                    )
                raw = sampler.finish(size)
                raw["success"] = True
                raw["error"] = None
                return raw, msg
            except (FloodWait, FloodPremiumWait) as fw:
                wait_s = float(getattr(fw, "value", 5) or 5)
                sampler.record_flood_wait(wait_s)
                if attempt == max_retries:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"FloodWait({wait_s}s) exhausted"
                    return raw, None
                await asyncio.sleep(wait_s + 1.0)
            except Exception as exc:
                sampler.record_retry(f"{type(exc).__name__}: {exc}")
                if attempt == max_retries:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"{type(exc).__name__}: {exc}"
                    return raw, None
                await asyncio.sleep(2.0 * attempt)

        raw = sampler.finish(0)
        raw["success"] = False
        raw["error"] = "Upload failed"
        return raw, None

    async def do_download(message: Any) -> dict[str, Any]:
        doc = getattr(message, "document", None) or getattr(message, "video", None)
        expected = int(getattr(doc, "file_size", 0) or 0)
        sampler = TransferSampler("download", expected, sample_interval)

        def on_progress(current: int, total: int) -> None:
            sampler.update(current, total)

        dl_kwargs: dict[str, Any] = {
            "file_name": str(dl_path),
            "progress": on_progress,
        }
        if use_dl_boost:
            dl_kwargs["use_experimental_download_boost"] = True
        dl_kwargs = _filter_kwargs(message.download, dl_kwargs)

        for attempt in range(1, max_retries + 1):
            dl_path.unlink(missing_ok=True)
            try:
                sampler.reset_clock()
                emit_event("phase", direction="download", total=expected, attempt=attempt)
                saved = await message.download(**dl_kwargs)
                saved_path = Path(saved) if saved else dl_path
                actual_size = saved_path.stat().st_size if saved_path.is_file() else 0
                if expected > 0 and actual_size != expected:
                    raise IOError(f"Size mismatch: got {actual_size}, expected {expected}")
                if actual_size <= 0:
                    raise IOError("Downloaded file is empty")
                raw = sampler.finish(actual_size)
                raw["success"] = True
                raw["error"] = None
                return raw
            except (FloodWait, FloodPremiumWait) as fw:
                wait_s = float(getattr(fw, "value", 5) or 5)
                sampler.record_flood_wait(wait_s)
                if attempt == max_retries:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"FloodWait({wait_s}s) exhausted"
                    return raw
                await asyncio.sleep(wait_s + 1.0)
            except Exception as exc:
                sampler.record_retry(f"{type(exc).__name__}: {exc}")
                if attempt == max_retries:
                    raw = sampler.finish(0)
                    raw["success"] = False
                    raw["error"] = f"{type(exc).__name__}: {exc}"
                    return raw
                await asyncio.sleep(2.0 * attempt)

        raw = sampler.finish(0)
        raw["success"] = False
        raw["error"] = "Download failed"
        return raw

    uploaded_msg_to_delete = None
    started = False
    try:
        emit_event("phase", direction="connect", dc=target_dc)
        await asyncio.wait_for(app.start(), timeout=60.0)
        started = True
        # Persist session string for reuse on subsequent tuning rounds/runs
        if not session_str and session_cache is not None and hasattr(app, "export_session_string"):
            try:
                exported = await app.export_session_string()
                if exported:
                    write_cached_session(session_cache, exported)
            except Exception:
                pass

        try:
            result["dc_id"] = await app.storage.dc_id()
        except Exception:
            result["dc_id"] = None

        if mode == "message_link":
            src_chat, src_msg_id = parse_message_link(cfg["message_link"])
            src_msg = await app.get_messages(chat_id=src_chat, message_ids=src_msg_id)
            if not src_msg or not (getattr(src_msg, "document", None) or getattr(src_msg, "video", None)):
                raise RuntimeError("Source message not found or has no downloadable document/video.")
            dl_res = await do_download(src_msg)
            result["download"] = dl_res
            if dl_res["success"] and dl_path.is_file():
                ul_res, sent_msg = await do_upload(dl_path)
                result["upload"] = ul_res
                if sent_msg is not None:
                    result["uploaded_message_id"] = sent_msg.id
                    if delete_uploaded:
                        uploaded_msg_to_delete = sent_msg.id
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
                target_msg = await app.get_messages(chat_id=int(shared_chat_id), message_ids=int(shared_msg_id))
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
                uploaded_msg_to_delete = sent_msg.id

        if uploaded_msg_to_delete is not None:
            try:
                await app.delete_messages(chat_id=chat_id, message_ids=uploaded_msg_to_delete)
            except Exception:
                pass
    except asyncio.TimeoutError:
        result["error"] = "TimeoutError: Connect/login timed out after 60s"
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if started:
            try:
                await asyncio.wait_for(app.stop(), timeout=10.0)
            except Exception:
                pass
        dl_path.unlink(missing_ok=True)
        # Clean up stray files created by Pyrogram if saved under slightly different name
        for leftover in work_dir.glob(f"{cfg['worker_id']}_r{cfg.get('round', 1)}_*"):
            leftover.unlink(missing_ok=True)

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
