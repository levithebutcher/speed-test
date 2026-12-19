"""
bench/report.py — Export benchmark results to JSON, CSV, and readable Telegram tables.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_run_id(prefix: str = "run") -> str:
    return f"{prefix}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"


def write_json_report(report: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def write_mtproto_csv(results: list[dict[str, Any]], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "worker_id",
        "label",
        "lib_version",
        "crypto_backend",
        "uvloop",
        "dc_id",
        "round",
        "params",
        "ul_success",
        "ul_avg_mib_s",
        "ul_avg_mbps",
        "ul_p10_mib_s",
        "ul_cov_pct",
        "ul_stalls",
        "ul_flood_waits",
        "ul_retries",
        "ul_stability",
        "ul_sec",
        "dl_success",
        "dl_avg_mib_s",
        "dl_avg_mbps",
        "dl_p10_mib_s",
        "dl_cov_pct",
        "dl_stalls",
        "dl_flood_waits",
        "dl_retries",
        "dl_stability",
        "dl_sec",
        "error",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in results:
            ul = row.get("upload") or {}
            dl = row.get("download") or {}
            writer.writerow({
                "worker_id": row.get("worker_id", ""),
                "label": row.get("label", ""),
                "lib_version": row.get("lib_version", ""),
                "crypto_backend": row.get("crypto_backend", ""),
                "uvloop": row.get("uvloop", ""),
                "dc_id": row.get("dc_id", ""),
                "round": row.get("round", 1),
                "params": json.dumps(row.get("params") or {}, sort_keys=True),
                "ul_success": ul.get("success", False),
                "ul_avg_mib_s": ul.get("avg_mib_s", 0.0),
                "ul_avg_mbps": ul.get("avg_mbps", 0.0),
                "ul_p10_mib_s": ul.get("p10_mib_s", 0.0),
                "ul_cov_pct": ul.get("cov_pct", 0.0),
                "ul_stalls": ul.get("stalls", 0),
                "ul_flood_waits": ul.get("flood_wait_count", 0),
                "ul_retries": ul.get("retries", 0),
                "ul_stability": ul.get("stability_score", 0.0),
                "ul_sec": ul.get("elapsed_sec", 0.0),
                "dl_success": dl.get("success", False),
                "dl_avg_mib_s": dl.get("avg_mib_s", 0.0),
                "dl_avg_mbps": dl.get("avg_mbps", 0.0),
                "dl_p10_mib_s": dl.get("p10_mib_s", 0.0),
                "dl_cov_pct": dl.get("cov_pct", 0.0),
                "dl_stalls": dl.get("stalls", 0),
                "dl_flood_waits": dl.get("flood_wait_count", 0),
                "dl_retries": dl.get("retries", 0),
                "dl_stability": dl.get("stability_score", 0.0),
                "dl_sec": dl.get("elapsed_sec", 0.0),
                "error": row.get("error") or "",
            })
    return path


def write_http_csv(results: list[dict[str, Any]], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "engine",
        "label",
        "url",
        "connections",
        "success",
        "size_bytes",
        "elapsed_sec",
        "avg_mib_s",
        "avg_mbps",
        "p10_mib_s",
        "cov_pct",
        "ttfb_sec",
        "stalls",
        "stability_score",
        "error",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in results:
            m = row.get("metrics") or {}
            writer.writerow({
                "engine": row.get("engine", ""),
                "label": row.get("label", ""),
                "url": row.get("url", ""),
                "connections": row.get("connections", 1),
                "success": m.get("success", False),
                "size_bytes": m.get("size_bytes", 0),
                "elapsed_sec": m.get("elapsed_sec", 0.0),
                "avg_mib_s": m.get("avg_mib_s", 0.0),
                "avg_mbps": m.get("avg_mbps", 0.0),
                "p10_mib_s": m.get("p10_mib_s", 0.0),
                "cov_pct": m.get("cov_pct", 0.0),
                "ttfb_sec": m.get("ttfb_sec", 0.0),
                "stalls": m.get("stalls", 0),
                "stability_score": m.get("stability_score", 0.0),
                "error": row.get("error") or m.get("error") or "",
            })
    return path


def _score_row_mtproto(row: dict[str, Any]) -> tuple[int, float]:
    ul = row.get("upload") or {}
    dl = row.get("download") or {}
    ok = int(bool(ul.get("success")) and bool(dl.get("success")))
    total_speed = (float(ul.get("avg_mib_s", 0.0)) if ul.get("success") else 0.0) + (
        float(dl.get("avg_mib_s", 0.0)) if dl.get("success") else 0.0
    )
    return (ok, total_speed)


def format_mtproto_table(results: list[dict[str, Any]]) -> str:
    """Compact monospace table safe for Telegram messages (MiB/s + stability)."""
    ordered = sorted(results, key=_score_row_mtproto, reverse=True)
    header = f"{'Library':<20} {'UL MiB/s':>8} {'DL MiB/s':>8} {'Stab':>5} {'FW':>2}"
    lines = [header, "-" * len(header)]
    for row in ordered:
        label = str(row.get("label", row.get("worker_id", "?")))[:20]
        ul = row.get("upload") or {}
        dl = row.get("download") or {}
        if not ul.get("success") and not dl.get("success"):
            lines.append(f"{label:<20} {'FAIL':>8} {'FAIL':>8} {'—':>5} {'—':>2}")
            continue
        ul_s = f"{ul['avg_mib_s']:.2f}" if ul.get("success") else "FAIL"
        dl_s = f"{dl['avg_mib_s']:.2f}" if dl.get("success") else "FAIL"
        stabs = [m["stability_score"] for m in (ul, dl) if m.get("success")]
        stab = f"{sum(stabs)/len(stabs):.0f}" if stabs else "—"
        fw = int(ul.get("flood_wait_count", 0)) + int(dl.get("flood_wait_count", 0))
        lines.append(f"{label:<20} {ul_s:>8} {dl_s:>8} {stab:>5} {fw:>2}")
    return "\n".join(lines)


def format_http_table(results: list[dict[str, Any]]) -> str:
    ordered = sorted(
        results,
        key=lambda r: (
            int(bool((r.get("metrics") or {}).get("success"))),
            float((r.get("metrics") or {}).get("avg_mib_s", 0.0)),
        ),
        reverse=True,
    )
    header = f"{'Engine':<19} {'MiB/s':>7} {'Mbps':>7} {'Time':>6} {'Stab':>5}"
    lines = [header, "-" * len(header)]
    for row in ordered:
        label = str(row.get("label", row.get("engine", "?")))[:19]
        m = row.get("metrics") or {}
        if not m.get("success"):
            lines.append(f"{label:<19} {'FAIL':>7} {'—':>7} {'—':>6} {'—':>5}")
            continue
        lines.append(
            f"{label:<19} {m['avg_mib_s']:>7.2f} {m['avg_mbps']:>7.1f} "
            f"{m['elapsed_sec']:>5.1f}s {m['stability_score']:>5.0f}"
        )
    return "\n".join(lines)
