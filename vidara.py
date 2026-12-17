from __future__ import annotations

import asyncio
import ipaddress
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


VIDARA_API_URL = "https://vidara.to/api/stream"
MAX_LEECH_MIB = 1900
MIB = 1024 * 1024
_VIDEO_CODE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_VIDEO_EXTENSIONS = {
    ".3gp",
    ".avi",
    ".flv",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".ts",
    ".webm",
    ".wmv",
}


class VidaraError(RuntimeError):
    pass


class DownloadTooLarge(DownloadError):
    pass


@dataclass(frozen=True)
class VidaraVideo:
    title: str
    stream_url: str


def parse_vidara_link(url: str) -> str:
    candidate = url.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"

    try:
        parsed = urlsplit(candidate)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise VidaraError("That Vidara link is not valid.") from exc

    if (
        parsed.scheme.lower() != "https"
        or hostname not in {"vidara.to", "www.vidara.to"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        raise VidaraError("Only HTTPS links from vidara.to are supported.")

    path_parts = [part for part in parsed.path.split("/") if part]
    if len(path_parts) == 2 and path_parts[0].lower() in {"e", "v"}:
        code = path_parts[1]
    elif len(path_parts) == 1:
        code = path_parts[0]
    else:
        raise VidaraError("That Vidara link does not look like a video page.")

    if not _VIDEO_CODE.fullmatch(code):
        raise VidaraError("That Vidara link has an invalid video code.")
    return code


def _validate_stream_url(stream_url: object) -> str:
    if not isinstance(stream_url, str):
        raise VidaraError("Vidara did not return a playable video stream.")

    try:
        parsed = urlsplit(stream_url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise VidaraError("Vidara returned an invalid video stream URL.") from exc

    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or hostname == "localhost"
        or hostname.endswith(".localhost")
    ):
        raise VidaraError("Vidara returned an unsupported video stream URL.")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise VidaraError("Vidara returned an unsupported video stream URL.")
    return stream_url


async def resolve_vidara_video(http: ClientSession, page_url: str) -> VidaraVideo:
    file_code = parse_vidara_link(page_url)
    try:
        async with http.post(
            VIDARA_API_URL,
            json={"filecode": file_code, "device": "web"},
            allow_redirects=False,
        ) as response:
            if response.status >= 400:
                raise VidaraError(f"Vidara returned HTTP {response.status}.")
            try:
                payload = await response.json(content_type=None)
            except (TypeError, ValueError) as exc:
                raise VidaraError("Vidara returned an unreadable response.") from exc
    except VidaraError:
        raise
    except (ClientError, asyncio.TimeoutError) as exc:
        raise VidaraError("Could not contact Vidara to resolve that link.") from exc

    if not isinstance(payload, dict):
        raise VidaraError("Vidara did not return video details.")

    title = payload.get("title")
    title = " ".join(title.split()) if isinstance(title, str) else ""
    stream_url = _validate_stream_url(payload.get("streaming_url"))
    return VidaraVideo(title=title[:900] or "Vidara video", stream_url=stream_url)


def _download_video(stream_url: str, output_dir: Path) -> Path:
    too_large = False

    def enforce_size_limit(status: dict) -> None:
        nonlocal too_large
        downloaded = status.get("downloaded_bytes") or 0
        estimate = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
        if max(downloaded, estimate) > MAX_LEECH_MIB * MIB:
            too_large = True
            raise DownloadTooLarge(
                f"Video exceeds the {MAX_LEECH_MIB} MiB limit."
            )

    options = {
        "format": "best[acodec!=none][vcodec!=none]/best",
        "outtmpl": str(output_dir / "video.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "cachedir": False,
        "max_filesize": MAX_LEECH_MIB * MIB,
        "progress_hooks": [enforce_size_limit],
    }

    try:
        with YoutubeDL(options) as downloader:
            info = downloader.extract_info(stream_url, download=True)
            if not isinstance(info, dict) or info.get("_type") == "playlist":
                raise VidaraError("The Vidara link did not resolve to one video.")

            filepath = info.get("filepath")
            candidate = Path(filepath) if isinstance(filepath, str) else None
            if candidate is None or not candidate.is_file():
                candidate = Path(downloader.prepare_filename(info))
            if not candidate.is_file():
                candidates = [
                    path
                    for path in output_dir.iterdir()
                    if path.is_file() and path.suffix.lower() in _VIDEO_EXTENSIONS
                ]
                candidate = max(
                    candidates,
                    key=lambda path: path.stat().st_size,
                    default=None,
                )
    except DownloadTooLarge as exc:
        raise VidaraError(
            f"Video exceeds the {MAX_LEECH_MIB} MiB limit."
        ) from exc
    except DownloadError as exc:
        if too_large or "max-filesize" in str(exc).lower():
            raise VidaraError(
                f"Video exceeds the {MAX_LEECH_MIB} MiB limit."
            ) from exc
        raise VidaraError(
            "Could not download that stream. The link may be unavailable "
            "or require access that this bot does not have."
        ) from exc

    if candidate is None or not candidate.is_file():
        raise VidaraError("The video downloader produced no output file.")
    if candidate.stat().st_size > MAX_LEECH_MIB * MIB:
        raise VidaraError(f"Video exceeds the {MAX_LEECH_MIB} MiB limit.")
    if candidate.stat().st_size == 0:
        raise VidaraError("The downloaded video is empty.")
    return candidate


async def download_vidara_video(stream_url: str, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    return await asyncio.to_thread(_download_video, stream_url, output_dir)


def create_leech_directory() -> tempfile.TemporaryDirectory[str]:
    temp_root = Path(__file__).resolve().parent / ".tmp"
    temp_root.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="vidara-", dir=temp_root)
