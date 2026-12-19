"""
bench/metrics.py — Transfer speed, stability, and formatting utilities.

Uses unambiguous unit labels everywhere:
  - mib_s : MiB/s (1,048,576 bytes/s) — matches tglib-bench
  - mb_s  : MB/s  (1,000,000 bytes/s)
  - mbps  : Mbps  (1,000,000 bits/s)
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

MIB = 1024 * 1024
MB = 1_000_000


def bytes_to_mib_s(size_bytes: int, elapsed_sec: float) -> float:
    if size_bytes <= 0 or elapsed_sec <= 0:
        return 0.0
    return (size_bytes / MIB) / elapsed_sec


def bytes_to_mb_s(size_bytes: int, elapsed_sec: float) -> float:
    if size_bytes <= 0 or elapsed_sec <= 0:
        return 0.0
    return (size_bytes / MB) / elapsed_sec


def bytes_to_mbps(size_bytes: int, elapsed_sec: float) -> float:
    if size_bytes <= 0 or elapsed_sec <= 0:
        return 0.0
    return (size_bytes * 8.0 / MB) / elapsed_sec


def percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (0..100)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * (max(0.0, min(100.0, pct)) / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def compute_stability_score(
    *,
    cov_pct: float,
    stalls: int,
    flood_wait_count: int,
    flood_wait_sec: float,
    retries: int,
) -> float:
    """Transparent 0–100 stability score (higher = smoother and more reliable)."""
    score = 100.0
    score -= min(40.0, max(0.0, cov_pct) * 0.7)
    score -= min(25.0, max(0, stalls) * 5.0)
    score -= min(25.0, max(0, flood_wait_count) * 6.0 + max(0.0, flood_wait_sec) * 0.5)
    score -= min(20.0, max(0, retries) * 7.0)
    return round(max(0.0, min(100.0, score)), 1)


@dataclass
class TransferMetrics:
    direction: str  # "upload" | "download"
    success: bool
    size_bytes: int = 0
    elapsed_sec: float = 0.0
    avg_mib_s: float = 0.0
    avg_mb_s: float = 0.0
    avg_mbps: float = 0.0
    median_mib_s: float = 0.0
    p10_mib_s: float = 0.0
    p90_mib_s: float = 0.0
    min_mib_s: float = 0.0
    max_mib_s: float = 0.0
    stdev_mib_s: float = 0.0
    cov_pct: float = 0.0
    ttfb_sec: float = 0.0
    stalls: int = 0
    flood_wait_count: int = 0
    flood_wait_sec: float = 0.0
    retries: int = 0
    cpu_avg_pct: float = 0.0
    ram_peak_mb: float = 0.0
    stability_score: float = 0.0
    error: Optional[str] = None
    sample_count: int = 0
    samples: list[list[float]] = field(default_factory=list)

    def to_dict(self, *, include_samples: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if not include_samples:
            data.pop("samples", None)
        return data


def summarize_transfer(
    *,
    direction: str,
    success: bool,
    size_bytes: int,
    elapsed_sec: float,
    samples: Optional[list[list[float]]] = None,
    ttfb_sec: float = 0.0,
    flood_wait_count: int = 0,
    flood_wait_sec: float = 0.0,
    retries: int = 0,
    error: Optional[str] = None,
) -> TransferMetrics:
    """
    Build TransferMetrics from raw elapsed totals and optional interval samples.

    Each sample row is: [elapsed_sec, bytes_done, inst_mib_s, cpu_pct, ram_mb]
    """
    raw_samples = list(samples or [])
    if not success or size_bytes <= 0 or elapsed_sec <= 0:
        return TransferMetrics(
            direction=direction,
            success=False,
            size_bytes=max(0, size_bytes),
            elapsed_sec=round(max(0.0, elapsed_sec), 3),
            ttfb_sec=round(max(0.0, ttfb_sec), 3),
            flood_wait_count=flood_wait_count,
            flood_wait_sec=round(flood_wait_sec, 2),
            retries=retries,
            stability_score=0.0,
            error=error or "Transfer failed",
            sample_count=len(raw_samples),
            samples=raw_samples,
        )

    avg_mib = bytes_to_mib_s(size_bytes, elapsed_sec)
    avg_mb = bytes_to_mb_s(size_bytes, elapsed_sec)
    avg_mbps = bytes_to_mbps(size_bytes, elapsed_sec)

    speeds = [float(row[2]) for row in raw_samples if len(row) >= 3 and row[2] >= 0]
    cpus = [float(row[3]) for row in raw_samples if len(row) >= 4 and row[3] >= 0]
    rams = [float(row[4]) for row in raw_samples if len(row) >= 5 and row[4] >= 0]

    # Exclude initial warmup sample from stall detection when multiple samples exist
    active_speeds = speeds[1:] if len(speeds) > 2 else speeds
    if active_speeds:
        med = statistics.median(active_speeds)
        p10 = percentile(active_speeds, 10)
        p90 = percentile(active_speeds, 90)
        mn = min(active_speeds)
        mx = max(active_speeds)
        mean = statistics.fmean(active_speeds)
        stdev = statistics.pstdev(active_speeds) if len(active_speeds) > 1 else 0.0
        cov = (stdev / mean * 100.0) if mean > 0 else 0.0
        stall_threshold = med * 0.2 if med > 0 else 0.0
        stalls = sum(1 for v in active_speeds if v <= 0.0 or (stall_threshold > 0 and v < stall_threshold))
    else:
        med = p10 = p90 = mn = mx = avg_mib
        stdev = 0.0
        cov = 0.0
        stalls = 0

    cpu_avg = statistics.fmean(cpus) if cpus else 0.0
    ram_peak = max(rams) if rams else 0.0
    stability = compute_stability_score(
        cov_pct=cov,
        stalls=stalls,
        flood_wait_count=flood_wait_count,
        flood_wait_sec=flood_wait_sec,
        retries=retries,
    )

    return TransferMetrics(
        direction=direction,
        success=True,
        size_bytes=size_bytes,
        elapsed_sec=round(elapsed_sec, 3),
        avg_mib_s=round(avg_mib, 2),
        avg_mb_s=round(avg_mb, 2),
        avg_mbps=round(avg_mbps, 2),
        median_mib_s=round(med, 2),
        p10_mib_s=round(p10, 2),
        p90_mib_s=round(p90, 2),
        min_mib_s=round(mn, 2),
        max_mib_s=round(mx, 2),
        stdev_mib_s=round(stdev, 2),
        cov_pct=round(cov, 1),
        ttfb_sec=round(max(0.0, ttfb_sec), 3),
        stalls=stalls,
        flood_wait_count=flood_wait_count,
        flood_wait_sec=round(flood_wait_sec, 2),
        retries=retries,
        cpu_avg_pct=round(cpu_avg, 1),
        ram_peak_mb=round(ram_peak, 1),
        stability_score=stability,
        error=None,
        sample_count=len(raw_samples),
        samples=raw_samples,
    )


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < MIB:
        return f"{num_bytes / 1024:.1f} KiB"
    if num_bytes < 1024 * MIB:
        return f"{num_bytes / MIB:.1f} MiB"
    return f"{num_bytes / (1024 * MIB):.2f} GiB"


def format_eta(seconds: float) -> str:
    if seconds <= 0 or seconds > 86400 or math.isnan(seconds) or math.isinf(seconds):
        return "—"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m {sec % 60}s"
    return f"{sec // 3600}h {(sec % 3600) // 60}m"


def format_bar(percent: float, width: int = 14) -> str:
    pct = max(0.0, min(100.0, percent))
    filled = int(round(width * pct / 100.0))
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct:.0f}%"
