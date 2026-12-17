import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vidara import (
    MAX_LEECH_MIB,
    MIB,
    VidaraError,
    download_vidara_video,
    resolve_vidara_video,
)


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        return False

    async def json(self, content_type=None):
        return self.payload


class FakeHttp:
    def __init__(self, response):
        self.response = response
        self.request = None

    def post(self, url, **kwargs):
        self.request = (url, kwargs)
        return self.response


class ResolveVidaraVideoTests(unittest.IsolatedAsyncioTestCase):
    async def test_resolves_title_and_stream_url(self):
        http = FakeHttp(
            FakeResponse(
                {
                    "title": "  My   authorized video ",
                    "streaming_url": "https://cdn.vidara.to/video.m3u8",
                }
            )
        )

        video = await resolve_vidara_video(
            http,
            "https://vidara.to/e/Abcd1234",
        )

        self.assertEqual(video.title, "My authorized video")
        self.assertEqual(video.stream_url, "https://cdn.vidara.to/video.m3u8")
        self.assertEqual(
            http.request[1]["json"],
            {"filecode": "Abcd1234", "device": "web"},
        )

    async def test_rejects_non_https_stream_url(self):
        http = FakeHttp(
            FakeResponse(
                {
                    "title": "Video",
                    "streaming_url": "http://cdn.vidara.to/video.m3u8",
                }
            )
        )
        with self.assertRaises(VidaraError):
            await resolve_vidara_video(http, "vidara.to/Abcd1234")


class DownloadVidaraVideoTests(unittest.IsolatedAsyncioTestCase):
    async def test_downloads_to_the_requested_temporary_folder(self):
        class FakeYoutubeDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def extract_info(self, stream_url, download):
                for hook in self.options["progress_hooks"]:
                    hook({"downloaded_bytes": 5, "total_bytes": 5})
                path = Path(self.options["outtmpl"].replace("%(ext)s", "mp4"))
                path.write_bytes(b"video")
                return {"filepath": str(path)}

            def prepare_filename(self, info):
                return info["filepath"]

        with tempfile.TemporaryDirectory() as directory:
            with patch("vidara.YoutubeDL", FakeYoutubeDL):
                path = await download_vidara_video(
                    "https://cdn.vidara.to/video.m3u8",
                    Path(directory),
                )
            self.assertEqual(path.read_bytes(), b"video")

    async def test_aborts_when_download_exceeds_the_size_limit(self):
        class OversizedYoutubeDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def extract_info(self, stream_url, download):
                hook = self.options["progress_hooks"][0]
                hook(
                    {
                        "downloaded_bytes": (MAX_LEECH_MIB + 1) * MIB,
                        "total_bytes": (MAX_LEECH_MIB + 1) * MIB,
                    }
                )

        with tempfile.TemporaryDirectory() as directory:
            with patch("vidara.YoutubeDL", OversizedYoutubeDL):
                with self.assertRaisesRegex(VidaraError, "1900 MiB"):
                    await download_vidara_video(
                        "https://cdn.vidara.to/video.m3u8",
                        Path(directory),
                    )


if __name__ == "__main__":
    unittest.main()
