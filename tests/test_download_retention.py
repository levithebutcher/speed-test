import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["API_ID"] = "12345"
os.environ["API_HASH"] = "test-api-hash"
os.environ["BOT_TOKEN"] = "12345:test-token"
os.environ["ADMIN_ID"] = "67890"

import download


class DownloadRetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.destination = Path(self.temp_dir.name) / "download.bin"

    def _successful_download(self, command, destination, timeout, cancel_check):
        Path(destination).write_bytes(b"test data")
        return True, 1.0, None

    def test_keeps_successful_file_when_requested(self):
        with patch("download._run_cmd", side_effect=self._successful_download):
            result = download.run_wget(
                "https://example.test/file.bin",
                user_id=1,
                dest=self.destination,
                keep_file=True,
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["file_path"], str(self.destination))
        self.assertTrue(self.destination.is_file())

    def test_removes_successful_file_by_default(self):
        with patch("download._run_cmd", side_effect=self._successful_download):
            result = download.run_wget(
                "https://example.test/file.bin",
                user_id=1,
                dest=self.destination,
            )

        self.assertTrue(result["success"])
        self.assertFalse(self.destination.exists())
        self.assertNotIn("file_path", result)

    def test_removes_partial_file_after_failure(self):
        def failed_download(command, destination, timeout, cancel_check):
            Path(destination).write_bytes(b"partial")
            return False, 1.0, "download failed"

        with patch("download._run_cmd", side_effect=failed_download):
            result = download.run_wget(
                "https://example.test/file.bin",
                user_id=1,
                dest=self.destination,
                keep_file=True,
            )

        self.assertFalse(result["success"])
        self.assertFalse(self.destination.exists())


if __name__ == "__main__":
    unittest.main()
