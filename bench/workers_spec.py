"""
bench/workers_spec.py — Isolated MTProto benchmark worker registry & venv manager.

Each Telegram library runs in its own isolated virtual environment so forks that
share the `pyrogram` import namespace (Kurigram, wzgram, pyrogrammod) never clash.
Uses `uv` when available (much faster on Google Colab), falling back to venv + pip.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from bench.config import ROOT_DIR

WORKERS_DIR = ROOT_DIR / "workers"


@dataclass(frozen=True)
class WorkerSpec:
    id: str
    label: str
    family: str  # "pyrogram" | "telethon" | "miniproto"
    script: str
    packages: tuple[str, ...]
    description: str
    default_enabled: bool = True
    min_python: tuple[int, int] = (3, 10)
    extra_env: dict[str, str] = field(default_factory=dict)
    default_params: dict[str, object] = field(default_factory=dict)


def _linux_only(pkg: str) -> str:
    return f"{pkg}; sys_platform != 'win32'"


WORKER_SPECS: dict[str, WorkerSpec] = {
    "kurigram_fast": WorkerSpec(
        id="kurigram_fast",
        label="Kurigram [fast]",
        family="pyrogram",
        script="pyrogram_family.py",
        packages=("kurigram[fast]>=2.2.0", "psutil>=5.9.0"),
        description="Kurigram + kuricrypt (Rust) + uvloop — timepaas-bot primary stack",
        default_enabled=True,
        extra_env={"BENCH_LIB_NAME": "kurigram"},
        default_params={"max_concurrent_transmissions": 10, "workers": 32, "uvloop": True},
    ),
    "kurigram_tgcrypto": WorkerSpec(
        id="kurigram_tgcrypto",
        label="Kurigram + tgcrypto",
        family="pyrogram",
        script="pyrogram_family.py",
        packages=(
            "kurigram>=2.2.0",
            "tgcrypto>=1.2.5",
            _linux_only("uvloop>=0.20.0"),
            "psutil>=5.9.0",
        ),
        description="A/B test: Kurigram with C-based tgcrypto instead of kuricrypt",
        default_enabled=False,
        extra_env={"BENCH_LIB_NAME": "kurigram"},
        default_params={"max_concurrent_transmissions": 10, "workers": 32, "uvloop": True},
    ),
    "wzgram_fast": WorkerSpec(
        id="wzgram_fast",
        label="wzgram [fast]",
        family="pyrogram",
        script="pyrogram_family.py",
        packages=("wzgram[fast]", "psutil>=5.9.0"),
        description="wzgram + WarpCrypto (Rust) + uvloop — #1 overall in tglib-bench",
        default_enabled=True,
        extra_env={"BENCH_LIB_NAME": "wzgram"},
        default_params={"max_concurrent_transmissions": 10, "workers": 32, "uvloop": True},
    ),
    "pyrogrammod_boost": WorkerSpec(
        id="pyrogrammod_boost",
        label="PyrogramMod (boost)",
        family="pyrogram",
        script="pyrogram_family.py",
        packages=(
            "pyrogrammod>=2.2.4",
            "tgcrypto>=1.2.4",
            _linux_only("uvloop>=0.20.0"),
            "psutil>=5.9.0",
        ),
        description="pyrogrammod with use_experimental_download_boost=True + tgcrypto",
        default_enabled=True,
        extra_env={"BENCH_LIB_NAME": "pyrogrammod"},
        default_params={"download_boost": True, "uvloop": True},
    ),
    "hydrogram": WorkerSpec(
        id="hydrogram",
        label="Hydrogram + tgcrypto",
        family="pyrogram",
        script="pyrogram_family.py",
        packages=(
            "hydrogram>=0.2.0",
            "tgcrypto>=1.2.5",
            _linux_only("uvloop>=0.20.0"),
            "psutil>=5.9.0",
        ),
        description="Modernized async Pyrogram fork using hydrogram namespace",
        default_enabled=True,
        extra_env={"BENCH_LIB_NAME": "hydrogram"},
        default_params={"max_concurrent_transmissions": 10, "workers": 32, "uvloop": True},
    ),
    "fasttelethon": WorkerSpec(
        id="fasttelethon",
        label="FastTelethon + cryptg",
        family="telethon",
        script="telethon_worker.py",
        packages=(
            "telethon>=1.39.0,<2.0.0",
            "cryptg>=0.5.0",
            _linux_only("uvloop>=0.20.0"),
            "psutil>=5.9.0",
        ),
        description="Fair disk-to-disk parallel MTProto senders + cryptg",
        default_enabled=True,
        extra_env={"BENCH_TELETHON_FAST": "1"},
        default_params={"connections": 16, "part_size_kb": 512, "uvloop": True},
    ),
    "telethon_default": WorkerSpec(
        id="telethon_default",
        label="Telethon (default)",
        family="telethon",
        script="telethon_worker.py",
        packages=("telethon>=1.39.0,<2.0.0", "cryptg>=0.5.0", "psutil>=5.9.0"),
        description="Sequential baseline Telethon with cryptg",
        default_enabled=False,
        extra_env={"BENCH_TELETHON_FAST": "0"},
        default_params={"uvloop": False},
    ),
    "miniproto": WorkerSpec(
        id="miniproto",
        label="miniproto",
        family="miniproto",
        script="miniproto_worker.py",
        packages=("miniproto>=0.1.0", "psutil>=5.9.0"),
        description="Minimal pure-async Python MTProto client (requires Python >= 3.13)",
        default_enabled=False,
        min_python=(3, 13),
    ),
}

DEFAULT_WORKER_ORDER: tuple[str, ...] = tuple(
    wid for wid, spec in WORKER_SPECS.items() if spec.default_enabled
)

# Ready-made tuning matrix for finding the fastest & most stable config on Colab
TUNING_PRESETS: dict[str, list[dict[str, object]]] = {
    "timepaas_vs_conns": [
        {"label_suffix": "conn=1", "max_concurrent_transmissions": 1, "workers": 16, "uvloop": True},
        {"label_suffix": "conn=4", "max_concurrent_transmissions": 4, "workers": 16, "uvloop": True},
        {"label_suffix": "conn=8", "max_concurrent_transmissions": 8, "workers": 32, "uvloop": True},
        {"label_suffix": "conn=10(tp)", "max_concurrent_transmissions": 10, "workers": 32, "uvloop": True},
        {"label_suffix": "conn=16", "max_concurrent_transmissions": 16, "workers": 32, "uvloop": True},
        {"label_suffix": "conn=10,no-uv", "max_concurrent_transmissions": 10, "workers": 32, "uvloop": False},
    ],
    "fasttelethon_conns": [
        {"label_suffix": "ft=4", "connections": 4, "part_size_kb": 512, "uvloop": True},
        {"label_suffix": "ft=8", "connections": 8, "part_size_kb": 512, "uvloop": True},
        {"label_suffix": "ft=16", "connections": 16, "part_size_kb": 512, "uvloop": True},
        {"label_suffix": "ft=20", "connections": 20, "part_size_kb": 512, "uvloop": True},
    ],
}


def venv_python_path(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _spec_fingerprint(spec: WorkerSpec) -> str:
    payload = "|".join([*spec.packages, f"py>={spec.min_python[0]}.{spec.min_python[1]}"])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def get_worker_script(spec: WorkerSpec) -> Path:
    return WORKERS_DIR / spec.script


async def _run_install_cmd(cmd: list[str], timeout_sec: float = 300.0) -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False, f"Install timed out after {timeout_sec:.0f}s"
    text = (out or b"").decode("utf-8", errors="replace").strip()
    return proc.returncode == 0, text[-1200:]


async def ensure_worker_venv(
    spec: WorkerSpec,
    venvs_dir: Path,
    *,
    force_reinstall: bool = False,
) -> tuple[Optional[Path], Optional[str]]:
    """
    Create and populate an isolated virtualenv for `spec`.

    Returns: (python_executable_path, error_message)
    """
    venvs_dir = Path(venvs_dir)
    venvs_dir.mkdir(parents=True, exist_ok=True)
    env_dir = venvs_dir / spec.id
    marker = env_dir / ".bench_spec_hash"
    py_exe = venv_python_path(env_dir)
    expected_hash = _spec_fingerprint(spec)

    if not force_reinstall and py_exe.is_file() and marker.is_file():
        if marker.read_text(encoding="utf-8").strip() == expected_hash:
            return py_exe, None

    uv_bin = shutil.which("uv")
    py_req = f"{spec.min_python[0]}.{spec.min_python[1]}"
    current_py = (sys.version_info.major, sys.version_info.minor)

    if not uv_bin and current_py < spec.min_python:
        return (
            None,
            f"Requires Python >= {py_req} (current {current_py[0]}.{current_py[1]}), "
            f"and `uv` is not installed to fetch it.",
        )

    if env_dir.exists() and (force_reinstall or not py_exe.is_file()):
        shutil.rmtree(env_dir, ignore_errors=True)

    if uv_bin:
        venv_cmd = [uv_bin, "venv", "--clear", str(env_dir)]
        if current_py < spec.min_python:
            venv_cmd.extend(["--python", py_req])
        ok, log = await _run_install_cmd(venv_cmd, timeout_sec=180.0)
        if not ok:
            return None, f"uv venv failed: {log}"
        install_cmd = [uv_bin, "pip", "install", "--python", str(py_exe), *spec.packages]
        ok, log = await _run_install_cmd(install_cmd, timeout_sec=420.0)
        if not ok:
            return None, f"uv pip install failed: {log}"
    else:
        ok, log = await _run_install_cmd([sys.executable, "-m", "venv", str(env_dir)], timeout_sec=120.0)
        if not ok:
            return None, f"venv creation failed: {log}"
        install_cmd = [str(py_exe), "-m", "pip", "install", "-q", "--upgrade", *spec.packages]
        ok, log = await _run_install_cmd(install_cmd, timeout_sec=420.0)
        if not ok:
            return None, f"pip install failed: {log}"

    marker.write_text(expected_hash, encoding="utf-8")
    return py_exe, None
