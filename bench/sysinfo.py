"""
bench/sysinfo.py — Runtime environment probe (Colab VM / VPS / local).

Collects OS, Python, CPU/RAM, free disk, installed binaries, and optional
egress IP/region metadata so benchmark results are always reproducible.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import psutil


def check_free_disk_gb(path: Path) -> float:
    target = path
    while not target.exists() and target.parent != target:
        target = target.parent
    usage = shutil.disk_usage(target)
    return usage.free / (1024 ** 3)


def _binary_version(name: str, args: tuple[str, ...] = ("--version",)) -> Optional[str]:
    exe = shutil.which(name)
    if not exe:
        return None
    try:
        out = subprocess.check_output(
            [exe, *args],
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
        )
        first = out.strip().splitlines()[0] if out.strip() else exe
        return first[:90]
    except Exception:
        return exe


async def _fetch_egress_info(timeout_sec: float = 5.0) -> dict[str, str]:
    try:
        import aiohttp
    except ImportError:
        return {}
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get("https://ipinfo.io/json") as resp:
                if resp.status != 200:
                    return {}
                raw = await resp.json(content_type=None)
                return {
                    "ip": str(raw.get("ip", "")),
                    "country": str(raw.get("country", "")),
                    "region": str(raw.get("region", "")),
                    "city": str(raw.get("city", "")),
                    "org": str(raw.get("org", "")),
                }
    except Exception:
        return {}


def detect_colab() -> bool:
    return bool(
        os.getenv("COLAB_RELEASE_TAG")
        or os.getenv("COLAB_GPU") is not None
        or Path("/content").is_dir() and "google.colab" in sys.modules
    )


def collect_sysinfo_sync(work_dir: Optional[Path] = None) -> dict[str, Any]:
    target = work_dir or Path.cwd()
    while not target.exists() and target.parent != target:
        target = target.parent
    disk = shutil.disk_usage(target)
    vm = psutil.virtual_memory()
    return {
        "is_colab": detect_colab(),
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "cpu_count": os.cpu_count() or 1,
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "ram_avail_gb": round(vm.available / (1024 ** 3), 2),
        "disk_path": str(target),
        "disk_total_gb": round(disk.total / (1024 ** 3), 2),
        "disk_free_gb": round(disk.free / (1024 ** 3), 2),
        "binaries": {
            "uv": _binary_version("uv"),
            "aria2c": _binary_version("aria2c"),
            "curl": _binary_version("curl"),
            "wget": _binary_version("wget"),
            "ffmpeg": _binary_version("ffmpeg", ("-version",)),
            "yt-dlp": _binary_version("yt-dlp"),
            "go": _binary_version("go", ("version",)),
        },
        "egress": {},
    }


async def collect_sysinfo(work_dir: Optional[Path] = None, *, include_egress: bool = True) -> dict[str, Any]:
    info = await asyncio.to_thread(collect_sysinfo_sync, work_dir)
    if include_egress:
        info["egress"] = await _fetch_egress_info()
    return info


def format_sysinfo(info: dict[str, Any]) -> str:
    egress = info.get("egress") or {}
    loc_parts = [p for p in (egress.get("city"), egress.get("region"), egress.get("country")) if p]
    loc = ", ".join(loc_parts) or "unknown"
    org = egress.get("org") or "unknown"
    ip_masked = egress.get("ip", "unknown")
    env_label = "Google Colab" if info.get("is_colab") else "Local / VPS"

    bins = info.get("binaries") or {}
    bin_lines = [
        f"  {'✓' if v else '✗'} {k}" + (f" ({v.split()[0] if k != 'ffmpeg' else 'OK'})" if v else " (missing)")
        for k, v in bins.items()
    ]
    return "\n".join([
        f"Environment: {env_label}",
        f"OS: {info.get('os')}",
        f"Python: {info.get('python')} | CPUs: {info.get('cpu_count')}",
        f"RAM: {info.get('ram_avail_gb')} / {info.get('ram_total_gb')} GB free",
        f"Disk ({info.get('disk_path')}): {info.get('disk_free_gb')} / {info.get('disk_total_gb')} GB free",
        f"Egress: {ip_masked} ({loc}) — {org}",
        "Binaries:",
        *bin_lines,
    ])


if __name__ == "__main__":
    print(json.dumps(asyncio.run(collect_sysinfo()), indent=2))
