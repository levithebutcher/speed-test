"""
bench/mtproto_runner.py — Orchestrates isolated MTProto benchmark runs.

Can be executed directly from CLI / Google Colab cells OR driven by the aiogram
control bot with live progress callbacks and cooperative cancellation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from bench.config import Settings, load_settings
from bench.metrics import summarize_transfer
from bench.report import (
    format_mtproto_table,
    utc_run_id,
    write_json_report,
    write_mtproto_csv,
)
from bench.sysinfo import collect_sysinfo
from bench.testfile import create_seed_file, safe_remove
from bench.workers_spec import (
    DEFAULT_WORKER_ORDER,
    TUNING_PRESETS,
    WORKER_SPECS,
    WorkerSpec,
    ensure_worker_venv,
    get_worker_script,
)

EVENT_PREFIX = "@@BENCH@@ "
ProgressCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]


async def _notify(cb: Optional[ProgressCallback], stage: str, payload: dict[str, Any]) -> None:
    if cb is None:
        return
    try:
        res = cb(stage, payload)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        pass


def _summarize_raw_direction(raw: Optional[dict[str, Any]], direction: str) -> dict[str, Any]:
    if not raw:
        return summarize_transfer(
            direction=direction,
            success=False,
            size_bytes=0,
            elapsed_sec=0.0,
            error="Not executed",
        ).to_dict(include_samples=False)
    metrics = summarize_transfer(
        direction=direction,
        success=bool(raw.get("success", False)),
        size_bytes=int(raw.get("size_bytes", 0) or 0),
        elapsed_sec=float(raw.get("elapsed_sec", 0.0) or 0.0),
        samples=raw.get("samples") or [],
        ttfb_sec=float(raw.get("ttfb_sec", 0.0) or 0.0),
        flood_wait_count=int(raw.get("flood_wait_count", 0) or 0),
        flood_wait_sec=float(raw.get("flood_wait_sec", 0.0) or 0.0),
        retries=int(raw.get("retries", 0) or 0),
        error=raw.get("error"),
    )
    return metrics.to_dict(include_samples=False)


async def _run_single_worker_subprocess(
    *,
    python_exe: Path,
    spec: WorkerSpec,
    job_cfg: dict[str, Any],
    settings: Settings,
    cancel_event: Optional[asyncio.Event],
    on_progress: Optional[ProgressCallback],
) -> dict[str, Any]:
    script = get_worker_script(spec)
    with tempfile.TemporaryDirectory(prefix=f"tgbench_{spec.id}_") as tmp_dir:
        cfg_path = Path(tmp_dir) / "job.json"
        out_path = Path(tmp_dir) / "result.json"
        cfg_path.write_text(json.dumps(job_cfg), encoding="utf-8")

        env = os.environ.copy()
        env["API_ID"] = str(settings.api_id)
        env["API_HASH"] = settings.api_hash
        env["BOT_TOKEN"] = settings.bot_token
        if settings.user_session_string:
            env["USER_SESSION_STRING"] = settings.user_session_string
        env["PYTHONUNBUFFERED"] = "1"
        env.update(spec.extra_env)

        proc = await asyncio.create_subprocess_exec(
            str(python_exe),
            str(script),
            "--config",
            str(cfg_path),
            "--output",
            str(out_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        tail_lines: list[str] = []

        async def drain_stdout() -> None:
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text.startswith(EVENT_PREFIX):
                    try:
                        event_data = json.loads(text[len(EVENT_PREFIX):])
                    except json.JSONDecodeError:
                        continue
                    event_name = str(event_data.pop("event", "progress"))
                    await _notify(on_progress, event_name, {"worker": spec.label, **event_data})
                elif text:
                    tail_lines.append(text)
                    if len(tail_lines) > 25:
                        tail_lines.pop(0)

        reader = asyncio.create_task(drain_stdout())
        start = asyncio.get_running_loop().time()
        try:
            while proc.returncode is None:
                if cancel_event and cancel_event.is_set():
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                    raise asyncio.CancelledError("Benchmark cancelled by user.")
                if asyncio.get_running_loop().time() - start > settings.transfer_timeout_sec:
                    proc.kill()
                    await proc.wait()
                    return {
                        "worker_id": spec.id,
                        "label": job_cfg.get("label", spec.label),
                        "params": job_cfg.get("params") or {},
                        "round": job_cfg.get("round", 1),
                        "error": f"Worker timed out after {settings.transfer_timeout_sec}s",
                    }
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
            await reader
        except asyncio.CancelledError:
            reader.cancel()
            raise
        except Exception as exc:
            reader.cancel()
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            return {
                "worker_id": spec.id,
                "label": job_cfg.get("label", spec.label),
                "params": job_cfg.get("params") or {},
                "round": job_cfg.get("round", 1),
                "error": f"Runner error: {type(exc).__name__}: {exc}",
            }

        if not out_path.is_file():
            hint = " | ".join(tail_lines[-5:]) if tail_lines else f"exit code {proc.returncode}"
            return {
                "worker_id": spec.id,
                "label": job_cfg.get("label", spec.label),
                "params": job_cfg.get("params") or {},
                "round": job_cfg.get("round", 1),
                "error": f"Worker exited without result: {hint}",
            }

        return json.loads(out_path.read_text(encoding="utf-8"))


async def run_mtproto_suite(
    settings: Settings,
    *,
    worker_ids: Optional[list[str]] = None,
    size_mb: Optional[int] = None,
    message_link: Optional[str] = None,
    rounds: Optional[int] = None,
    tuning_preset: Optional[str] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
    reuse_venvs: bool = True,
) -> dict[str, Any]:
    """Run an isolated MTProto library shootout or tuning sweep."""
    settings.ensure_dirs()
    run_id = utc_run_id("mtproto")
    chosen_ids = [wid for wid in (worker_ids or list(DEFAULT_WORKER_ORDER)) if wid in WORKER_SPECS]
    if not chosen_ids:
        raise ValueError("No valid MTProto worker IDs selected.")

    chosen_rounds = max(1, int(rounds or settings.bench_rounds))
    link = (message_link if message_link is not None else settings.message_link).strip()
    mode = "message_link" if link else "seed_file"
    chosen_size_mb = min(settings.max_file_size_mb, max(1, int(size_mb or settings.default_file_size_mb)))

    await _notify(on_progress, "sysinfo", {"message": "Collecting VM / Colab environment info..."})
    sysinfo = await collect_sysinfo(settings.work_dir, include_egress=True)

    run_work_dir = settings.work_dir / run_id
    run_work_dir.mkdir(parents=True, exist_ok=True)
    seed_path: Optional[Path] = None

    jobs: list[tuple[WorkerSpec, str, dict[str, Any], int]] = []
    if tuning_preset and tuning_preset in TUNING_PRESETS:
        base_spec = WORKER_SPECS[chosen_ids[0]]
        for r in range(1, chosen_rounds + 1):
            for preset in TUNING_PRESETS[tuning_preset]:
                merged = dict(base_spec.default_params)
                suffix = str(preset.get("label_suffix", ""))
                for k, v in preset.items():
                    if k != "label_suffix":
                        merged[k] = v
                label = f"{base_spec.id}:{suffix}" if suffix else base_spec.label
                jobs.append((base_spec, label, merged, r))
    else:
        for r in range(1, chosen_rounds + 1):
            for wid in chosen_ids:
                spec = WORKER_SPECS[wid]
                jobs.append((spec, spec.label, dict(spec.default_params), r))

    results: list[dict[str, Any]] = []
    shared_chat_id: Optional[int] = None
    shared_msg_id: Optional[int] = None

    try:
        if mode == "seed_file":
            await _notify(on_progress, "seed", {"size_mb": chosen_size_mb})
            seed_path = await asyncio.to_thread(
                create_seed_file,
                settings.work_dir / f"seed_{chosen_size_mb}mib.bin",
                chosen_size_mb,
                min_free_gb=settings.min_free_disk_gb,
                reuse=True,
            )

        # Provision isolated venvs once per unique worker ID
        py_map: dict[str, Path] = {}
        venv_errors: dict[str, str] = {}
        for spec_id in dict.fromkeys(spec.id for spec, _, _, _ in jobs):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError("Benchmark cancelled by user.")
            spec = WORKER_SPECS[spec_id]
            await _notify(on_progress, "venv", {"worker": spec.label, "worker_id": spec_id})
            py_exe, err = await ensure_worker_venv(
                spec,
                settings.venvs_dir,
                force_reinstall=not reuse_venvs,
            )
            if py_exe is not None:
                py_map[spec_id] = py_exe
            else:
                venv_errors[spec_id] = err or "Failed to prepare venv"

        for idx, (spec, label, params, round_num) in enumerate(jobs, start=1):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError("Benchmark cancelled by user.")

            if spec.id in venv_errors:
                results.append({
                    "worker_id": spec.id,
                    "label": label,
                    "lib_version": "",
                    "crypto_backend": "",
                    "uvloop": params.get("uvloop", False),
                    "dc_id": None,
                    "params": params,
                    "round": round_num,
                    "upload": _summarize_raw_direction(None, "upload"),
                    "download": _summarize_raw_direction(None, "download"),
                    "error": f"Skipped (env): {venv_errors[spec.id]}",
                })
                continue

            await _notify(
                on_progress,
                "worker_start",
                {"index": idx, "total_jobs": len(jobs), "worker": label, "round": round_num},
            )
            keep_as_shared = mode == "seed_file" and shared_msg_id is None
            job_cfg: dict[str, Any] = {
                "worker_id": spec.id,
                "label": label,
                "mode": mode,
                "seed_path": str(seed_path) if seed_path else "",
                "message_link": link,
                "bench_chat_id": settings.bench_chat_id,
                "shared_chat_id": shared_chat_id,
                "shared_msg_id": shared_msg_id,
                "keep_as_shared": keep_as_shared,
                "delete_uploaded": True,
                "telegram_dc_id": settings.telegram_dc_id,
                "work_dir": str(run_work_dir),
                "session_cache": str(settings.sessions_dir / f"{spec.id}.session_str"),
                "sample_interval_sec": settings.sample_interval_sec,
                "params": params,
                "round": round_num,
            }

            raw = await _run_single_worker_subprocess(
                python_exe=py_map[spec.id],
                spec=spec,
                job_cfg=job_cfg,
                settings=settings,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
            if keep_as_shared and raw.get("uploaded_message_id"):
                shared_chat_id = settings.bench_chat_id
                shared_msg_id = int(raw["uploaded_message_id"])

            row = {
                "worker_id": spec.id,
                "label": raw.get("label", label),
                "lib_version": raw.get("lib_version", ""),
                "crypto_backend": raw.get("crypto_backend", ""),
                "uvloop": raw.get("uvloop", False),
                "dc_id": raw.get("dc_id"),
                "params": raw.get("params", params),
                "round": round_num,
                "upload": _summarize_raw_direction(raw.get("upload"), "upload"),
                "download": _summarize_raw_direction(raw.get("download"), "download"),
                "error": raw.get("error"),
            }
            results.append(row)
            await _notify(on_progress, "worker_result", row)
    finally:
        safe_remove(run_work_dir)

    report = {
        "run_id": run_id,
        "suite": "mtproto",
        "mode": mode,
        "size_mb": chosen_size_mb if mode == "seed_file" else None,
        "message_link": link or None,
        "tuning_preset": tuning_preset,
        "rounds": chosen_rounds,
        "shared_msg_id": shared_msg_id,
        "sysinfo": sysinfo,
        "results": results,
    }
    json_path = write_json_report(report, settings.results_dir / f"{run_id}.json")
    csv_path = write_mtproto_csv(results, settings.results_dir / f"{run_id}.csv")
    report["json_path"] = str(json_path)
    report["csv_path"] = str(csv_path)
    report["table"] = format_mtproto_table(results)
    return report


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Run isolated MTProto speed & stability benchmarks")
    parser.add_argument(
        "--workers",
        default=",".join(DEFAULT_WORKER_ORDER),
        help=f"Comma-separated worker IDs. Available: {', '.join(WORKER_SPECS)}",
    )
    parser.add_argument("--size-mb", type=int, default=None, help="Seed file size in MiB")
    parser.add_argument("--message-link", default=None, help="Existing Telegram message link (tglib-bench mode)")
    parser.add_argument("--rounds", type=int, default=None, help="Number of repeat rounds")
    parser.add_argument("--preset", default=None, choices=list(TUNING_PRESETS), help="Tuning sweep preset")
    parser.add_argument("--timeout", type=int, default=240, help="Per-worker timeout in seconds (default: 240)")
    parser.add_argument("--force-reinstall", action="store_true")
    args = parser.parse_args()

    settings = load_settings(require_bot_token=not bool(os.getenv("USER_SESSION_STRING", "").strip()))
    if args.timeout and args.timeout > 0:
        from dataclasses import replace

        settings = replace(settings, transfer_timeout_sec=int(args.timeout))
    workers = [w.strip() for w in args.workers.split(",") if w.strip()]
    last_progress_print = {"t": 0.0}

    async def log_progress(stage: str, payload: dict[str, Any]) -> None:
        if stage == "sysinfo":
            print("-> Checking Colab VM (disk, RAM, IP)...", flush=True)
        elif stage == "seed":
            print(f"-> Preparing {payload.get('size_mb')} MiB random test file...", flush=True)
        elif stage == "venv":
            print(f"-> Environment ready check: {payload.get('worker')}", flush=True)
        elif stage == "worker_start":
            last_progress_print["t"] = 0.0
            print(
                f"\n[{payload.get('index')}/{payload.get('total_jobs')}] "
                f"Testing {payload.get('worker')} (round {payload.get('round')})...",
                flush=True,
            )
        elif stage == "start":
            print(
                f"   connected setup: v{payload.get('lib_version')} | "
                f"crypto={payload.get('crypto_backend')} | uvloop={payload.get('uvloop')}",
                flush=True,
            )
        elif stage == "phase":
            total_mib = int(payload.get("total", 0) or 0) / (1024 * 1024)
            print(f"   -> {payload.get('direction')} started ({total_mib:.1f} MiB)...", flush=True)
        elif stage == "progress":
            now = asyncio.get_running_loop().time()
            if now - last_progress_print["t"] < 4.0:
                return
            last_progress_print["t"] = now
            cur_mib = int(payload.get("current", 0) or 0) / (1024 * 1024)
            tot_mib = int(payload.get("total", 0) or 0) / (1024 * 1024)
            pct = (cur_mib / tot_mib * 100.0) if tot_mib > 0 else 0.0
            print(
                f"      [{payload.get('direction')}] {cur_mib:.1f}/{tot_mib:.1f} MiB "
                f"({pct:.0f}%) @ {payload.get('inst_mib_s', 0):.2f} MiB/s",
                flush=True,
            )
        elif stage == "flood_wait":
            print(
                f"   ! FloodWait ({payload.get('direction')}): "
                f"{payload.get('wait_sec')}s (#{payload.get('count')})",
                flush=True,
            )
        elif stage == "retry":
            print(
                f"   ! Retry ({payload.get('direction')}): #{payload.get('retries')} — {payload.get('reason')}",
                flush=True,
            )
        elif stage == "worker_result":
            ul = payload.get("upload") or {}
            dl = payload.get("download") or {}
            if payload.get("error"):
                print(f"   FAIL | {payload.get('error')}", flush=True)
            else:
                def _fmt_side(m: dict[str, Any]) -> str:
                    if not m.get("success"):
                        return f"FAIL ({m.get('error')})"
                    return (
                        f"{m['avg_mib_s']:.2f} MiB/s "
                        f"(p10={m['p10_mib_s']:.1f}, cov={m['cov_pct']:.0f}%, "
                        f"stalls={m['stalls']}, fw={m['flood_wait_count']}, stab={m['stability_score']:.0f})"
                    )

                print(
                    f"   OK   | UL: {_fmt_side(ul)} | DL: {_fmt_side(dl)} | "
                    f"DC{payload.get('dc_id')} | {payload.get('crypto_backend')} | uvloop={payload.get('uvloop')}",
                    flush=True,
                )

    report = asyncio.run(
        run_mtproto_suite(
            settings,
            worker_ids=workers,
            size_mb=args.size_mb,
            message_link=args.message_link,
            rounds=args.rounds,
            tuning_preset=args.preset,
            on_progress=log_progress,
            reuse_venvs=not args.force_reinstall,
        )
    )
    print("\n================ FINAL RANKING ================")
    print(report["table"])
    ok_rows = [
        r for r in report["results"]
        if (r.get("upload") or {}).get("success") and (r.get("download") or {}).get("success")
    ]
    if ok_rows:
        best = max(ok_rows, key=lambda r: r["upload"]["avg_mib_s"] + r["download"]["avg_mib_s"])
        print(
            f"\nWinner: {best['label']} — "
            f"UL {best['upload']['avg_mib_s']:.2f} MiB/s | "
            f"DL {best['download']['avg_mib_s']:.2f} MiB/s | "
            f"DC{best.get('dc_id')} | {best.get('crypto_backend')}"
        )
    errs = [r for r in report["results"] if r.get("error")]
    if errs:
        print("\nErrors:")
        for e in errs:
            print(f"  - {e['label']}: {e['error']}")
    print(f"\nSaved JSON: {report['json_path']}")
    print(f"Saved CSV:  {report['csv_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
