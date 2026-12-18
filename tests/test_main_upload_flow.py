import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ["API_ID"] = "12345"
os.environ["API_HASH"] = "test-api-hash"
os.environ["BOT_TOKEN"] = "12345:test-token"
os.environ["ADMIN_ID"] = "67890"

import main
from state import State, get_session


class FakeReporter:
    def __init__(self):
        self.messages = []

    async def update(self, text, force=False):
        self.messages.append(text)


class MainUploadFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_uploads_and_removes_the_prepared_sample(self):
        user_id = 123456
        session = get_session(user_id)
        session.reset()
        session.url = "https://example.test/file.bin"
        session.engine = "wget"
        session.progress_message_id = 42
        session.state = State.RUNNING

        with tempfile.TemporaryDirectory() as temp_dir:
            sample_path = Path(temp_dir) / "sample.bin"
            sample_path.write_bytes(b"test data")
            download_result = {
                "engine": "wget",
                "success": True,
                "time_sec": 1.0,
                "size_bytes": 9,
                "speed_mbps": 8.0,
                "connections": 1,
                "error": None,
            }
            sample_result = dict(download_result, file_path=str(sample_path))
            reporter = FakeReporter()
            client = SimpleNamespace(send_message=AsyncMock())
            upload_result = {
                "success": True,
                "speed_mbps": 12.5,
                "time_sec": 0.72,
                "error": None,
            }

            with patch("main.ProgressReporter", return_value=reporter), \
                patch(
                    "main.run_download",
                    side_effect=[download_result, sample_result],
                ), \
                patch(
                    "main.upload_to_telegram",
                    new_callable=AsyncMock,
                    return_value=upload_result,
                ) as upload, \
                patch("main.is_cancelled", return_value=False), \
                patch("main.check_size_limit", return_value=(True, "")), \
                patch("main.validate_for_upload", return_value=(True, "")):
                await main.run_test(client, user_id)

            upload.assert_awaited_once()
            self.assertEqual(upload.await_args.kwargs["file_path"], sample_path)
            self.assertFalse(sample_path.exists())
            self.assertTrue(
                any("Telegram upload: 12.50 MB/s" in text for text in reporter.messages)
            )
            client.send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
