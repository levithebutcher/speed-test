"""
download.py — Download engine wrappers.

Har engine (wget, curl, aria2c) ko subprocess se chalata hai.
Time measure karta hai, file size check karta hai, speed calculate karta hai.

Return format (sab engines ke liye same):
    {
        "engine": "aria2c",
        "connections": 16,
        "url": "...",
        "success": True/False,
        "time_sec": 20.6,
        "size_bytes": 1048576000,
        "speed_mbps": 48.6,
        "error": None or "...",
    }
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from config import (
    DOWNLOAD_TIMEOUT_SEC,
    MAX_FILE_SIZE_BYTES,
    TEMP_DIR,
)
from state import is_cancelled


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------
def _cleanup(path: Path) -> None:
    """File ya directory safely delete karo."""
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    except Exception:
        pass


def _file_size(path: Path) -> int:
    """File ka size bytes mein, agar exist nahi toh 0."""
    try:
        return path.stat().st_size
    except Exception:
        return 0


def _speed_mbps(size_bytes: int, time_sec: float) -> float:
    """MB/s mein speed (1 MB = 1024*1024 bytes)."""
    if time_sec <= 0 or size_bytes <= 0:
        return 0.0
    return (size_bytes / (1024 * 1024)) / time_sec


def _result(
    engine: str,
    url: str,
    success: bool,
    time_sec: float,
    size_bytes: int,
    connections: int = 1,
    error: Optional[str] = None,
) -> dict:
    return {
        "engine": engine,
        "connections": connections,
        "url": url,
        "success": success,
        "time_sec": round(time_sec, 2),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "speed_mbps": round(_speed_mbps(size_bytes, time_sec), 2),
        "error": error,
    }


def _run_cmd(
    cmd: list[str],
    dest: Path,
    timeout: int,
    cancel_check: Callable[[], bool],
) -> tuple[bool, float, Optional[str]]:
    """
    Subprocess run karo with timeout + cancellation polling.

    Returns: (success, elapsed_sec, error_msg)
    """
    start = time.time()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        while True:
            if cancel_check():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return False, time.time() - start, "Cancelled by user"

            if proc.poll() is not None:
                break

            if time.time() - start > timeout:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return False, time.time() - start, f"Timeout after {timeout}s"

            time.sleep(0.5)

        elapsed = time.time() - start
        if proc.returncode != 0:
            return False, elapsed, f"Exit code {proc.returncode}"
        return True, elapsed, None

    except Exception as e:
        try:
            proc.kill()
        except Exception:
            pass
        return False, time.time() - start, str(e)


# ---------------------------------------------------------------
# Engine: wget
# ---------------------------------------------------------------
def run_wget(
    url: str,
    user_id: int,
    dest: Optional[Path] = None,
    timeout: int = DOWNLOAD_TIMEOUT_SEC,
    keep_file: bool = False,
) -> dict:
    """wget se download — single connection baseline."""
    dest = dest or (TEMP_DIR / f"wget_{user_id}.bin")
    _cleanup(dest)

    cmd = [
        "wget",
        "-q",                    # quiet
        "--show-progress",       # progress dikhao (log mein)
        "-O", str(dest),         # output file
        "--timeout=30",
        "--tries=1",
        url,
    ]

    success, elapsed, error = _run_cmd(
        cmd, dest, timeout, lambda: is_cancelled(user_id)
    )
    size = _file_size(dest)
    success = success and size > 0
    if not success and not error:
        error = "Download produced no file"
    result = _result(
        engine="wget",
        url=url,
        success=success,
        time_sec=elapsed,
        size_bytes=size,
        connections=1,
        error=error,
    )
    if success and keep_file:
        result["file_path"] = str(dest)
    else:
        _cleanup(dest)
    return result


# ---------------------------------------------------------------
# Engine: curl
# ---------------------------------------------------------------
def run_curl(
    url: str,
    user_id: int,
    dest: Optional[Path] = None,
    timeout: int = DOWNLOAD_TIMEOUT_SEC,
    keep_file: bool = False,
) -> dict:
    """curl se download — single connection alternative."""
    dest = dest or (TEMP_DIR / f"curl_{user_id}.bin")
    _cleanup(dest)

    cmd = [
        "curl",
        "-s",                    # silent
        "-L",                    # follow redirects
        "-o", str(dest),
        "--max-time", str(timeout),
        url,
    ]

    success, elapsed, error = _run_cmd(
        cmd, dest, timeout, lambda: is_cancelled(user_id)
    )
    size = _file_size(dest)
    success = success and size > 0
    if not success and not error:
        error = "Download produced no file"
    result = _result(
        engine="curl",
        url=url,
        success=success,
        time_sec=elapsed,
        size_bytes=size,
        connections=1,
        error=error,
    )
    if success and keep_file:
        result["file_path"] = str(dest)
    else:
        _cleanup(dest)
    return result


# ---------------------------------------------------------------
# Engine: aria2c (multi-connection)
# ---------------------------------------------------------------
def run_aria2c(
    url: str,
    user_id: int,
    connections: int = 16,
    dest: Optional[Path] = None,
    timeout: int = DOWNLOAD_TIMEOUT_SEC,
    keep_file: bool = False,
) -> dict:
    """aria2c se download — multi-connection (usually fastest)."""
    dest = dest or (TEMP_DIR / f"aria2c_{user_id}.bin")
    _cleanup(dest)

    cmd = [
        "aria2c",
        "-x", str(connections),      # connections per server
        "-s", str(connections),      # splits
        "-k", "1M",                  # 1MB chunk
        "--min-split-size=1M",
        "--max-connection-per-server", str(connections),
        "--summary-interval=0",      # summary spam band
        "--console-log-level=warn",
        "-d", str(dest.parent),
        "-o", dest.name,
        "--allow-overwrite=true",
        url,
    ]

    success, elapsed, error = _run_cmd(
        cmd, dest, timeout, lambda: is_cancelled(user_id)
    )
    size = _file_size(dest)
    success = success and size > 0
    if not success and not error:
        error = "Download produced no file"
    result = _result(
        engine="aria2c",
        url=url,
        success=success,
        time_sec=elapsed,
        size_bytes=size,
        connections=connections,
        error=error,
    )
    if success and keep_file:
        result["file_path"] = str(dest)
    else:
        _cleanup(dest)
    return result


# ---------------------------------------------------------------
# Unified dispatcher
# ---------------------------------------------------------------
def run_download(
    engine: str,
    url: str,
    user_id: int,
    connections: int = 16,
    timeout: int = DOWNLOAD_TIMEOUT_SEC,
    keep_file: bool = False,
) -> dict:
    """
    Engine ke naam se sahi function call karo.

    engine: "wget" | "curl" | "aria2c"
    """
    engine = engine.lower().strip()

    if engine == "wget":
        return run_wget(url, user_id, timeout=timeout, keep_file=keep_file)
    elif engine == "curl":
        return run_curl(url, user_id, timeout=timeout, keep_file=keep_file)
    elif engine == "aria2c":
        return run_aria2c(
            url,
            user_id,
            connections=connections,
            timeout=timeout,
            keep_file=keep_file,
        )
    else:
        return _result(
            engine=engine,
            url=url,
            success=False,
            time_sec=0,
            size_bytes=0,
            connections=connections,
            error=f"Unknown engine: {engine}",
        )


# ---------------------------------------------------------------
# Sanity check — file size limit
# ---------------------------------------------------------------
def check_size_limit(size_bytes: int) -> tuple[bool, str]:
    """File size limit ke andar hai?"""
    if size_bytes <= 0:
        return True, ""
    if size_bytes > MAX_FILE_SIZE_BYTES:
        return False, (
            f"File {size_bytes / (1024*1024):.0f} MB hai, "
            f"limit {MAX_FILE_SIZE_BYTES / (1024*1024):.0f} MB. "
            f"Chhoti file try karo."
        )
    return True, ""