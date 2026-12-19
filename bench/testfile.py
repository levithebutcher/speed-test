"""
bench/testfile.py — Local random seed file generator, HTTP HEAD probe, and cleanup.

Generates incompressible random bytes (so TLS/server compression never skews speed)
using streaming 4 MiB chunks after checking free disk space.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from bench.metrics import MIB
from bench.sysinfo import check_free_disk_gb


class InsufficientDiskError(RuntimeError):
    """Raised when there is not enough free disk space for a benchmark run."""


def ensure_free_disk(target_dir: Path, required_bytes: int, min_free_gb: float = 2.5) -> float:
    """Ensure disk has space for required_bytes plus safety headroom."""
    free_gb = check_free_disk_gb(target_dir)
    needed_gb = (required_bytes / (1024 ** 3)) + min_free_gb
    if free_gb < needed_gb:
        raise InsufficientDiskError(
            f"Not enough disk space in {target_dir}: {free_gb:.2f} GiB free, "
            f"need at least {needed_gb:.2f} GiB (file + {min_free_gb:.1f} GiB headroom)."
        )
    return free_gb


def create_seed_file(
    dest: Path,
    size_mb: int,
    *,
    min_free_gb: float = 2.5,
    chunk_bytes: int = 4 * MIB,
    reuse: bool = True,
) -> Path:
    """Create a random incompressible file of size_mb MiB."""
    target_bytes = size_mb * MIB
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if reuse and dest.is_file() and dest.stat().st_size == target_bytes:
        return dest

    # Keep 2x room (seed file + downloaded copy during Telegram round-trip)
    ensure_free_disk(dest.parent, target_bytes * 2, min_free_gb=min_free_gb)

    tmp_path = dest.with_suffix(dest.suffix + ".tmp")
    written = 0
    try:
        with open(tmp_path, "wb") as handle:
            while written < target_bytes:
                step = min(chunk_bytes, target_bytes - written)
                handle.write(os.urandom(step))
                written += step
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest


def sha256_file(path: Path, chunk_bytes: int = 4 * MIB) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_bytes)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def safe_remove(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)
    except OSError:
        pass


def validate_downloaded_payload(path: Path) -> tuple[bool, Optional[str]]:
    """
    Reject empty files and small HTML/JS error pages masquerading as downloads
    (adapted from timepaas-bot's _validate_downloaded_file).
    """
    if not path.is_file():
        return False, "Output file missing"
    size = path.stat().st_size
    if size <= 0:
        return False, "Downloaded file is empty (0 bytes)"
    if size < 1024 * 1024:
        try:
            with open(path, "rb") as handle:
                prefix = handle.read(2048).lower()
        except OSError as exc:
            return False, f"Cannot read output file: {exc}"
        if b"<!doctype html" in prefix or b"<html" in prefix or b"<head" in prefix:
            return False, "Server returned HTML error page instead of binary/media"
        if b"access denied" in prefix or b"too many requests" in prefix:
            return False, "Server returned rate-limit/access-denied text"
    return True, None


async def probe_url_info(
    url: str,
    headers: Optional[dict[str, str]] = None,
    timeout_sec: float = 15.0,
) -> dict:
    """
    Probe Content-Length, Accept-Ranges, and final status before downloading.
    Falls back from HEAD to a 1-byte Range GET when servers block HEAD.
    """
    import aiohttp

    req_headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) tg-speed-bench/1.0"}
    if headers:
        req_headers.update(headers)

    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    info = {
        "ok": False,
        "status": 0,
        "content_length": 0,
        "supports_range": False,
        "content_type": "",
        "error": None,
    }
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.head(url, headers=req_headers, allow_redirects=True) as resp:
                info["status"] = resp.status
                info["content_type"] = resp.headers.get("Content-Type", "")
                if 200 <= resp.status < 400:
                    cl = resp.headers.get("Content-Length", "")
                    if cl.isdigit():
                        info["content_length"] = int(cl)
                    info["supports_range"] = "bytes" in resp.headers.get("Accept-Ranges", "").lower()
                    info["ok"] = True

            if not info["ok"] or info["content_length"] <= 0 or not info["supports_range"]:
                probe_headers = dict(req_headers)
                probe_headers["Range"] = "bytes=0-0"
                async with session.get(url, headers=probe_headers, allow_redirects=True) as resp:
                    info["status"] = resp.status
                    info["content_type"] = resp.headers.get("Content-Type", info["content_type"])
                    if resp.status == 206:
                        info["ok"] = True
                        info["supports_range"] = True
                        cr = resp.headers.get("Content-Range", "")
                        match = re.search(r"/(\d+)$", cr)
                        if match:
                            info["content_length"] = int(match.group(1))
                    elif 200 <= resp.status < 300:
                        info["ok"] = True
                        cl = resp.headers.get("Content-Length", "")
                        if cl.isdigit():
                            info["content_length"] = int(cl)
                    else:
                        info["error"] = f"HTTP {resp.status}"
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info
