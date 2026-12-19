# Telegram Speed & Stability Bench

A modular, Google Colab–ready benchmark suite for measuring **real Telegram upload/download speed and stability** across MTProto libraries, tuning parameters, and HTTP/HLS download engines.

Inspired by [`rojvv/tglib-bench`](https://github.com/rojvv/tglib-bench) and tailored for the real transfer stack used by `timepaas-bot`.

## Why this architecture?

- **Isolated venv per Telegram library** (`uv` when available, fallback to `venv` + `pip`): forks that share the `pyrogram` import namespace (`Kurigram`, `wzgram`, `pyrogrammod`) never collide.
- **Fair disk-to-disk transfers**: avoids `BytesIO` RAM skew; uploads random incompressible seed files (or downloads a shared `t.me` `MESSAGE_LINK` across all libraries) and verifies byte sizes.
- **Stability metrics (not just one average):** `MiB/s`, `MB/s`, `Mbps`, median, P10/P90, min/max, jitter (`CoV%`), TTFB, stalls, `FloodWait` hits/wait seconds, retries, CPU%, peak RAM, crypto backend, `uvloop` status, Telegram DC ID, and a 0–100 **Stability Score**.
- **Safe `aiogram 3` Control Bot:** uses Cloud Bot API strictly for UI & JSON/CSV export—zero namespace clashes, lock-guarded progress editing honoring `TelegramRetryAfter`, proper `CallbackQuery.from_user` auth, and cooperative cancellation.
- **Hardened HTTP / HLS suite:** tests `aria2c_rpc` (`aioaria2`), `aria2c_cli` (safely capped at `-x 1..16`), `aiohttp_range` (206 parallel byte-range), `curl_cffi`, `curl --fail`, `wget` (async stream draining—no pipe deadlock), `yt-dlp`, and `ffmpeg_hls` with HEAD/Range probing, disk checks, HTML-error rejection, and `.aria2` cleanup.

## Quick Start (Google Colab)

Upload [`colab_speed_bench.ipynb`](colab_speed_bench.ipynb) to Google Colab and run Cells 2–5, then choose:
- **Cell 6:** direct CLI benchmarks (`python -m bench.mtproto_runner` / `python -m bench.http_bench`)
- **Cell 7:** interactive Telegram Control Bot (`python -m bot.main`)

## CLI Usage

```bash
# MTProto library shootout (100 MiB random seed)
python -m bench.mtproto_runner --workers kurigram_fast,wzgram_fast,pyrogrammod_boost,hydrogram,fasttelethon --size-mb 100

# A/B test kuricrypt vs tgcrypto
python -m bench.mtproto_runner --workers kurigram_fast,kurigram_tgcrypto --size-mb 100

# Tune Kurigram concurrency & uvloop
python -m bench.mtproto_runner --workers kurigram_fast --preset timepaas_vs_conns --size-mb 100

# Tune FastTelethon parallel connections
python -m bench.mtproto_runner --workers fasttelethon --preset fasttelethon_conns --size-mb 100

# Use a shared Telegram message (tglib-bench style)
python -m bench.mtproto_runner --workers kurigram_fast,wzgram_fast,fasttelethon --message-link "https://t.me/c/1234567890/42"

# HTTP / HLS download benchmark
python -m bench.http_bench --url "https://sgp.download.datapacket.com/100mb.bin" --connections 16
python -m bench.http_bench --url "https://example.com/stream/index.m3u8"
```

## Bot Commands

- `/start` — Main menu
- `/bench` — Select MTProto libraries, file size, rounds, tuning presets, or a `t.me` link
- `/http` — Benchmark direct HTTP or `.m3u8` HLS URLs
- `/sysinfo` — VM disk, RAM, CPU, egress IP/region, and installed binaries
- `/status` — Current session status
- `/export` — Re-send the latest JSON & CSV report files
- `/cancel` — Cooperatively cancel a running benchmark

## Security

- Copy `.env.example` to `.env` (never commit `.env`).
- `.gitignore` excludes `.env`, `*.session*`, `*.session_str`, `venvs/`, `runs/`, `results/`, and temp media files.
- Secrets (`API_HASH`, `BOT_TOKEN`, `USER_SESSION_STRING`) are passed via environment variables, never CLI arguments.
- Cached per-worker session strings under `runs/sessions/` are written with `0o600` permissions.

## Tests

```bash
python -m unittest discover -s tests -v
```
