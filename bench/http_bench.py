"""
bench/http_bench.py — Async HTTP & HLS (.m3u8) download benchmark suite.

Tests the real-world download engines used by timepaas-bot plus baselines:
  - aria2c_rpc    : Persistent aria2c RPC daemon via aioaria2 (capped at -x 1..16)
  - aria2c_cli    : Subprocess aria2c (-x 1..16, --file-allocation=none, .aria2 cleanup)
  - aiohttp_range : Concurrent HTTP byte-range downloader (requires 206 Partial Content)
  - curl_cffi     : Direct stream with Chrome TLS impersonation
  - curl          : curl -f -L (rejects HTTP 4xx/5xx error pages!)
  - wget          : wget with async stream draining (zero pipe deadlock!)
  - ytdlp         : yt-dlp (best for HLS .m3u8 and video pages)
  - ffmpeg_hls    : ffmpeg -c copy remux (for HLS .m3u8 playlists)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlparse

import psutil

from bench.config import Settings, load_settings
from bench.metrics import summarize_transfer
from bench.report import (
    format_http_table,
    utc_run_id,
    write_http_csv,
    write_json_report,
)
from bench.sysinfo import collect_sysinfo
from bench.testfile import (
    ensure_free_disk,
    probe_url_info,
    safe_remove,
    validate_downloaded_payload,
)

ProgressCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

ALL_DIRECT_ENGINES = ("aria2c_rpc", "aria2c_cli", "aiohttp_range", "curl_cffi", "curl", "wget")
ALL_HLS_ENGINES = ("ytdlp", "ffmpeg_hls")


def clamp_aria2_connections(connections: int) -> int:
    """Stock aria2c enforces 1 <= --max-connection-per-server <= 16 (exit code 28 otherwise)."""
    return max(1, min(16, int(connections)))


def is_hls_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return path.endswith(".m3u8") or ".m3u8" in url.lower()


def build_aria2_cli_cmd(
    aria2_bin: str,
    url: str,
    dest: Path,
    connections: int,
    headers: Optional[dict[str, str]] = None,
) -> list[str]:
    conn = clamp_aria2_connections(connections)
    cmd = [
        aria2_bin,
        f"--max-connection-per-server={conn}",
        f"--split={conn}",
        "--min-split-size=1M",
        "--file-allocation=none",
        "--disk-cache=128M",
        "--stream-piece-selector=geom",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--summary-interval=0",
        "--console-log-level=warn",
        "--timeout=60",
        "--connect-timeout=20",
        "--max-tries=3",
        "--retry-wait=2",
        f"--user-agent={DEFAULT_UA}",
        "-d", str(dest.parent.resolve()),
        "-o", dest.name,
    ]
    if headers:
        for k, v in headers.items():
            if k.lower() == "user-agent":
                cmd.append(f"--user-agent={v}")
            else:
                cmd.append(f"--header={k}: {v}")
    cmd.append(url)
    return cmd


def build_curl_cmd(
    curl_bin: str,
    url: str,
    dest: Path,
    timeout_sec: int,
    headers: Optional[dict[str, str]] = None,
) -> list[str]:
    cmd = [
        curl_bin,
        "--fail",             # Reject HTTP 4xx/5xx instead of saving error HTML as exit 0!
        "--location",
        "--silent",
        "--show-error",
        "--max-time", str(timeout_sec),
        "-A", DEFAULT_UA,
        "-o", str(dest),
    ]
    if headers:
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    return cmd


def build_wget_cmd(
    wget_bin: str,
    url: str,
    dest: Path,
    timeout_sec: int,
    headers: Optional[dict[str, str]] = None,
) -> list[str]:
    cmd = [
        wget_bin,
        "-nv",                # Non-verbose (stderr drained asynchronously too!)
        "--timeout=30",
        "--tries=1",
        f"--user-agent={DEFAULT_UA}",
        "-O", str(dest),
    ]
    if headers:
        for k, v in headers.items():
            cmd.extend(["--header", f"{k}: {v}"])
    cmd.append(url)
    return cmd


def cleanup_download_artifacts(dest: Path) -> None:
    """Remove downloaded file and any leftover .aria2 / .part sidecar files."""
    dest.unlink(missing_ok=True)
    dest.with_name(dest.name + ".aria2").unlink(missing_ok=True)
    dest.with_name(dest.name + ".part").unlink(missing_ok=True)


class _LocalSampler:
    def __init__(self, interval_sec: float = 1.0) -> None:
        self.interval_sec = max(0.25, interval_sec)
        self.started_at = time.monotonic()
        self.last_at = self.started_at
        self.last_bytes = 0
        self.ttfb_sec = 0.0
        self.samples: list[list[float]] = []
        self._proc = psutil.Process(os.getpid())
        try:
            self._proc.cpu_percent(interval=None)
        except Exception:
            pass

    def update(self, current_bytes: int, *, force: bool = False) -> None:
        now = time.monotonic()
        if self.ttfb_sec <= 0.0 and current_bytes > 0:
            self.ttfb_sec = now - self.started_at
        dt = now - self.last_at
        if not force and dt < self.interval_sec:
            return
        if dt <= 0:
            return
        db = max(0, current_bytes - self.last_bytes)
        inst_mib = (db / (1024 * 1024)) / dt
        try:
            cpu = float(self._proc.cpu_percent(interval=None))
            ram_mb = float(self._proc.memory_info().rss) / (1024 * 1024)
        except Exception:
            cpu, ram_mb = 0.0, 0.0
        self.samples.append([round(now - self.started_at, 3), current_bytes, round(inst_mib, 3), round(cpu, 1), round(ram_mb, 1)])
        self.last_at = now
        self.last_bytes = current_bytes

    def finish(self, final_bytes: int) -> tuple[float, float, list[list[float]]]:
        elapsed = max(0.001, time.monotonic() - self.started_at)
        if final_bytes > self.last_bytes:
            self.update(final_bytes, force=True)
        return elapsed, self.ttfb_sec, self.samples


async def _notify(cb: Optional[ProgressCallback], stage: str, payload: dict[str, Any]) -> None:
    if cb is None:
        return
    try:
        res = cb(stage, payload)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        pass


async def _run_subprocess_download(
    cmd: list[str],
    dest: Path,
    timeout_sec: int,
    sample_interval_sec: float,
    cancel_event: Optional[asyncio.Event],
) -> tuple[bool, int, float, float, list[list[float]], Optional[str]]:
    """
    Execute a downloader subprocess while:
      1. Continuously draining combined stdout/stderr (prevents OS pipe deadlock!)
      2. Sampling output file growth for throughput/stability stats
      3. Enforcing timeout and cooperative cancellation
    """
    sampler = _LocalSampler(sample_interval_sec)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError as exc:
        return False, 0, 0.0, 0.0, [], f"Binary not found: {exc.filename or cmd[0]}"
    except Exception as exc:
        return False, 0, 0.0, 0.0, [], f"Launch failed: {type(exc).__name__}: {exc}"

    output_tail: list[str] = []

    async def drain() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace").strip()
            if text:
                output_tail.append(text[-300:])
                if len(output_tail) > 5:
                    output_tail.pop(0)

    drain_task = asyncio.create_task(drain())
    start = time.monotonic()

    try:
        while proc.returncode is None:
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                raise asyncio.CancelledError("Download cancelled by user.")
            if time.monotonic() - start > timeout_sec:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                elapsed, ttfb, samples = sampler.finish(dest.stat().st_size if dest.is_file() else 0)
                return False, 0, elapsed, ttfb, samples, f"Timeout after {timeout_sec}s"
            cur_size = dest.stat().st_size if dest.is_file() else 0
            sampler.update(cur_size)
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.4)
            except asyncio.TimeoutError:
                pass
        await drain_task
    except asyncio.CancelledError:
        drain_task.cancel()
        raise

    size = dest.stat().st_size if dest.is_file() else 0
    elapsed, ttfb, samples = sampler.finish(size)
    if proc.returncode != 0:
        tail = " | ".join(output_tail)[-300:] if output_tail else f"exit code {proc.returncode}"
        return False, size, elapsed, ttfb, samples, f"Exit {proc.returncode}: {tail}"

    ok, err = validate_downloaded_payload(dest)
    if not ok:
        return False, size, elapsed, ttfb, samples, err
    return True, size, elapsed, ttfb, samples, None


async def _run_aiohttp_range(
    url: str,
    dest: Path,
    *,
    connections: int,
    total_size: int,
    timeout_sec: int,
    sample_interval_sec: float,
    headers: Optional[dict[str, str]],
    cancel_event: Optional[asyncio.Event],
) -> tuple[bool, int, float, float, list[list[float]], Optional[str]]:
    import aiohttp

    if total_size <= 0:
        return False, 0, 0.0, 0.0, [], "Server did not report Content-Length for range download"

    workers = max(1, min(16, int(connections)))
    chunk_len = (total_size + workers - 1) // workers
    req_headers = {"User-Agent": DEFAULT_UA}
    if headers:
        req_headers.update(headers)

    sampler = _LocalSampler(sample_interval_sec)
    written = 0
    connector = aiohttp.TCPConnector(limit=workers, enable_cleanup_closed=True)
    timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=20, sock_read=60)

    try:
        with open(dest, "wb") as out_f:
            out_f.truncate(total_size)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async def fetch_range(start_b: int, end_b: int) -> None:
                    nonlocal written
                    r_headers = dict(req_headers)
                    r_headers["Range"] = f"bytes={start_b}-{end_b}"
                    async with session.get(url, headers=r_headers, allow_redirects=True) as resp:
                        if resp.status != 206:
                            raise RuntimeError(f"Expected HTTP 206 for Range, got {resp.status}")
                        pos = start_b
                        async for data in resp.content.iter_chunked(256 * 1024):
                            if cancel_event and cancel_event.is_set():
                                raise asyncio.CancelledError("Download cancelled by user.")
                            out_f.seek(pos)
                            out_f.write(data)
                            pos += len(data)
                            written += len(data)
                            sampler.update(written)

                tasks = []
                for idx in range(workers):
                    s_b = idx * chunk_len
                    e_b = min(total_size - 1, s_b + chunk_len - 1)
                    if s_b <= e_b:
                        tasks.append(fetch_range(s_b, e_b))
                await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        elapsed, ttfb, samples = sampler.finish(written)
        return False, written, elapsed, ttfb, samples, f"{type(exc).__name__}: {exc}"

    elapsed, ttfb, samples = sampler.finish(written)
    if written != total_size:
        return False, written, elapsed, ttfb, samples, f"Range size mismatch: {written} != {total_size}"
    ok, err = validate_downloaded_payload(dest)
    return ok, written, elapsed, ttfb, samples, err


async def _run_curl_cffi(
    url: str,
    dest: Path,
    *,
    timeout_sec: int,
    sample_interval_sec: float,
    headers: Optional[dict[str, str]],
    cancel_event: Optional[asyncio.Event],
) -> tuple[bool, int, float, float, list[list[float]], Optional[str]]:
    try:
        from curl_cffi.requests import AsyncSession  # type: ignore
    except ImportError:
        return False, 0, 0.0, 0.0, [], "curl_cffi not installed"

    sampler = _LocalSampler(sample_interval_sec)
    written = 0
    try:
        async with AsyncSession(impersonate="chrome") as session:
            async with session.stream("GET", url, headers=headers or {}, timeout=timeout_sec, allow_redirects=True) as resp:
                if resp.status_code >= 400:
                    return False, 0, 0.0, 0.0, [], f"HTTP {resp.status_code}"
                with open(dest, "wb") as out_f:
                    async for chunk in resp.aiter_content(chunk_size=256 * 1024):
                        if cancel_event and cancel_event.is_set():
                            raise asyncio.CancelledError("Download cancelled by user.")
                        if not chunk:
                            continue
                        out_f.write(chunk)
                        written += len(chunk)
                        sampler.update(written)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        elapsed, ttfb, samples = sampler.finish(written)
        return False, written, elapsed, ttfb, samples, f"{type(exc).__name__}: {exc}"

    elapsed, ttfb, samples = sampler.finish(written)
    ok, err = validate_downloaded_payload(dest)
    return ok, written, elapsed, ttfb, samples, err


async def _run_aria2_rpc(
    url: str,
    dest: Path,
    *,
    connections: int,
    rpc_port: int,
    timeout_sec: int,
    sample_interval_sec: float,
    headers: Optional[dict[str, str]],
    cancel_event: Optional[asyncio.Event],
) -> tuple[bool, int, float, float, list[list[float]], Optional[str]]:
    try:
        from aioaria2 import Aria2WebsocketClient  # type: ignore
    except ImportError:
        return False, 0, 0.0, 0.0, [], "aioaria2 not installed"

    aria2_bin = shutil.which("aria2c")
    if not aria2_bin:
        return False, 0, 0.0, 0.0, [], "aria2c binary missing"

    conn = clamp_aria2_connections(connections)
    rpc_url = f"http://127.0.0.1:{rpc_port}/jsonrpc"
    daemon_cmd = [
        aria2_bin,
        "--enable-rpc=true",
        "--rpc-listen-all=false",
        f"--rpc-listen-port={rpc_port}",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--file-allocation=none",
        f"--max-connection-per-server={conn}",
        f"--split={conn}",
        "--min-split-size=1M",
        "--disk-cache=128M",
        "--stream-piece-selector=geom",
        "--summary-interval=0",
        "--quiet=true",
    ]
    daemon = await asyncio.create_subprocess_exec(
        *daemon_cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    client = None
    gid = None
    sampler = _LocalSampler(sample_interval_sec)
    try:
        for _ in range(15):
            await asyncio.sleep(0.25)
            if daemon.returncode is not None:
                return False, 0, 0.0, 0.0, [], f"aria2c RPC daemon exited ({daemon.returncode})"
            try:
                client = await asyncio.wait_for(Aria2WebsocketClient.new(rpc_url), timeout=2.0)
                await client.getVersion()
                break
            except Exception:
                client = None
        if client is None:
            return False, 0, 0.0, 0.0, [], "Timed out connecting to aria2c RPC"

        options: dict[str, Any] = {
            "dir": str(dest.parent.resolve()),
            "out": dest.name,
            "user-agent": DEFAULT_UA,
            "max-connection-per-server": str(conn),
            "split": str(conn),
            "min-split-size": "1M",
            "allow-overwrite": "true",
            "auto-file-renaming": "false",
        }
        if headers:
            options["header"] = [f"{k}: {v}" for k, v in headers.items()]

        sampler = _LocalSampler(sample_interval_sec)
        gid = await client.addUri([url], options=options)
        start = time.monotonic()
        while True:
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError("Download cancelled by user.")
            if time.monotonic() - start > timeout_sec:
                return False, 0, time.monotonic() - start, sampler.ttfb_sec, sampler.samples, f"Timeout after {timeout_sec}s"
            st = await client.tellStatus(gid, ["status", "completedLength", "errorCode", "errorMessage"])
            status = st.get("status", "")
            done = int(st.get("completedLength", 0) or 0)
            sampler.update(done)
            if status == "complete":
                break
            if status in ("error", "removed"):
                elapsed, ttfb, samples = sampler.finish(done)
                return False, done, elapsed, ttfb, samples, f"aria2c {st.get('errorCode')}: {st.get('errorMessage')}"
            await asyncio.sleep(0.35)

        size = dest.stat().st_size if dest.is_file() else 0
        elapsed, ttfb, samples = sampler.finish(size)
        ok, err = validate_downloaded_payload(dest)
        return ok, size, elapsed, ttfb, samples, err
    finally:
        if client is not None:
            if gid:
                try:
                    await client.forceRemove(gid)
                    await client.removeDownloadResult(gid)
                except Exception:
                    pass
            try:
                await client.close()
            except Exception:
                pass
        if daemon.returncode is None:
            daemon.terminate()
            try:
                await asyncio.wait_for(daemon.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                daemon.kill()
                await daemon.wait()


async def run_single_http_engine(
    engine: str,
    url: str,
    dest: Path,
    *,
    connections: int = 16,
    probe: Optional[dict[str, Any]] = None,
    timeout_sec: int = 600,
    sample_interval_sec: float = 1.0,
    rpc_port: int = 6800,
    headers: Optional[dict[str, str]] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> dict[str, Any]:
    cleanup_download_artifacts(dest)
    eng = engine.lower().strip()
    conn = clamp_aria2_connections(connections) if "aria2" in eng else (connections if eng == "aiohttp_range" else 1)
    label = f"{eng} ({conn}c)" if eng in ("aria2c_rpc", "aria2c_cli", "aiohttp_range") else eng

    try:
        if eng == "aria2c_cli":
            exe = shutil.which("aria2c")
            if not exe:
                raw = (False, 0, 0.0, 0.0, [], "aria2c binary missing")
            else:
                cmd = build_aria2_cli_cmd(exe, url, dest, conn, headers)
                raw = await _run_subprocess_download(cmd, dest, timeout_sec, sample_interval_sec, cancel_event)
        elif eng == "aria2c_rpc":
            raw = await _run_aria2_rpc(
                url, dest, connections=conn, rpc_port=rpc_port,
                timeout_sec=timeout_sec, sample_interval_sec=sample_interval_sec,
                headers=headers, cancel_event=cancel_event,
            )
        elif eng == "aiohttp_range":
            if probe and not probe.get("supports_range"):
                raw = (False, 0, 0.0, 0.0, [], "Server does not support HTTP Range (206)")
            else:
                raw = await _run_aiohttp_range(
                    url, dest, connections=conn,
                    total_size=int((probe or {}).get("content_length", 0) or 0),
                    timeout_sec=timeout_sec, sample_interval_sec=sample_interval_sec,
                    headers=headers, cancel_event=cancel_event,
                )
        elif eng == "curl_cffi":
            raw = await _run_curl_cffi(
                url, dest, timeout_sec=timeout_sec,
                sample_interval_sec=sample_interval_sec, headers=headers,
                cancel_event=cancel_event,
            )
        elif eng == "curl":
            exe = shutil.which("curl")
            if not exe:
                raw = (False, 0, 0.0, 0.0, [], "curl binary missing")
            else:
                cmd = build_curl_cmd(exe, url, dest, timeout_sec, headers)
                raw = await _run_subprocess_download(cmd, dest, timeout_sec, sample_interval_sec, cancel_event)
        elif eng == "wget":
            exe = shutil.which("wget")
            if not exe:
                raw = (False, 0, 0.0, 0.0, [], "wget binary missing")
            else:
                cmd = build_wget_cmd(exe, url, dest, timeout_sec, headers)
                raw = await _run_subprocess_download(cmd, dest, timeout_sec, sample_interval_sec, cancel_event)
        elif eng == "ytdlp":
            exe = shutil.which("yt-dlp")
            if not exe:
                raw = (False, 0, 0.0, 0.0, [], "yt-dlp binary missing")
            else:
                cmd = [exe, "--no-warnings", "--no-playlist", "-o", str(dest), url]
                if headers:
                    for k, v in headers.items():
                        cmd.extend(["--add-header", f"{k}:{v}"])
                raw = await _run_subprocess_download(cmd, dest, timeout_sec, sample_interval_sec, cancel_event)
        elif eng == "ffmpeg_hls":
            exe = shutil.which("ffmpeg")
            if not exe:
                raw = (False, 0, 0.0, 0.0, [], "ffmpeg binary missing")
            else:
                cmd = [exe, "-y", "-hide_banner", "-loglevel", "error", "-i", url, "-c", "copy", str(dest)]
                raw = await _run_subprocess_download(cmd, dest, timeout_sec, sample_interval_sec, cancel_event)
        else:
            raw = (False, 0, 0.0, 0.0, [], f"Unknown HTTP engine: {eng}")
    finally:
        cleanup_download_artifacts(dest)

    ok, size, elapsed, ttfb, samples, err = raw
    metrics = summarize_transfer(
        direction="download",
        success=ok,
        size_bytes=size,
        elapsed_sec=elapsed,
        samples=samples,
        ttfb_sec=ttfb,
        error=err,
    ).to_dict(include_samples=False)
    return {
        "engine": eng,
        "label": label,
        "url": url,
        "connections": conn,
        "metrics": metrics,
        "error": err,
    }


async def run_http_suite(
    settings: Settings,
    *,
    url: str,
    engines: Optional[list[str]] = None,
    connections: Optional[int] = None,
    headers: Optional[dict[str, str]] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> dict[str, Any]:
    """Probe URL, verify disk space, benchmark selected HTTP/HLS engines, and save report."""
    settings.ensure_dirs()
    run_id = utc_run_id("http")
    hls = is_hls_url(url)
    chosen_engines = engines or list(ALL_HLS_ENGINES if hls else ALL_DIRECT_ENGINES)
    conn = clamp_aria2_connections(connections or settings.default_aria2_connections)

    await _notify(on_progress, "probe", {"url": url, "hls": hls})
    probe = None if hls else await probe_url_info(url, headers=headers)
    if probe and probe.get("content_length", 0) > settings.max_file_size_bytes:
        raise ValueError(
            f"Remote file is {probe['content_length'] / (1024**2):.0f} MiB, "
            f"exceeding MAX_FILE_SIZE_MB={settings.max_file_size_mb}."
        )
    if probe and probe.get("content_length", 0) > 0:
        ensure_free_disk(settings.work_dir, int(probe["content_length"]), min_free_gb=settings.min_free_disk_gb)

    sysinfo = await collect_sysinfo(settings.work_dir, include_egress=True)
    run_dir = settings.work_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    try:
        for idx, eng in enumerate(chosen_engines, start=1):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError("Download benchmark cancelled by user.")
            await _notify(on_progress, "engine_start", {"index": idx, "total": len(chosen_engines), "engine": eng})
            ext = ".mp4" if hls else ".bin"
            dest = run_dir / f"{eng}_{idx}{ext}"
            res = await run_single_http_engine(
                eng,
                url,
                dest,
                connections=conn,
                probe=probe,
                timeout_sec=settings.download_timeout_sec,
                sample_interval_sec=settings.sample_interval_sec,
                rpc_port=settings.aria2_rpc_port,
                headers=headers,
                cancel_event=cancel_event,
            )
            results.append(res)
            await _notify(on_progress, "engine_done", {"engine": eng, "success": res["metrics"]["success"], "error": res.get("error")})
    finally:
        safe_remove(run_dir)

    report = {
        "run_id": run_id,
        "suite": "http",
        "url": url,
        "is_hls": hls,
        "probe": probe,
        "sysinfo": sysinfo,
        "results": results,
    }
    json_path = write_json_report(report, settings.results_dir / f"{run_id}.json")
    csv_path = write_http_csv(results, settings.results_dir / f"{run_id}.csv")
    report["json_path"] = str(json_path)
    report["csv_path"] = str(csv_path)
    report["table"] = format_http_table(results)
    return report


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Benchmark HTTP & HLS download engines")
    parser.add_argument("--url", required=True, help="Direct download or .m3u8 URL")
    parser.add_argument("--engines", default=None, help="Comma-separated engine names")
    parser.add_argument("--connections", type=int, default=16, help="Connections for aria2c / aiohttp_range (max 16)")
    args = parser.parse_args()

    settings = load_settings(require_bot_token=False)
    engines = [e.strip() for e in args.engines.split(",") if e.strip()] if args.engines else None
    report = asyncio.run(run_http_suite(settings, url=args.url, engines=engines, connections=args.connections))
    print("\n" + report["table"])
    print(f"\nSaved JSON: {report['json_path']}")
    print(f"Saved CSV:  {report['csv_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
