import sys
import tempfile
import unittest
from pathlib import Path

from bench.http_bench import (
    build_aria2_cli_cmd,
    build_curl_cmd,
    build_wget_cmd,
    clamp_aria2_connections,
    cleanup_download_artifacts,
    is_hls_url,
    run_single_http_engine,
)
from bench.testfile import validate_downloaded_payload


class HttpBenchTests(unittest.IsolatedAsyncioTestCase):
    def test_aria2_connections_clamped_to_16(self):
        self.assertEqual(clamp_aria2_connections(32), 16)
        self.assertEqual(clamp_aria2_connections(0), 1)
        cmd = build_aria2_cli_cmd("aria2c", "https://example.com/a.bin", Path("a.bin"), 32)
        self.assertIn("--max-connection-per-server=16", cmd)
        self.assertIn("--split=16", cmd)
        self.assertIn("--file-allocation=none", cmd)

    def test_curl_includes_fail_flag_and_wget_avoids_show_progress(self):
        curl_cmd = build_curl_cmd("curl", "https://example.com/a.bin", Path("a.bin"), 60)
        self.assertIn("--fail", curl_cmd)
        wget_cmd = build_wget_cmd("wget", "https://example.com/a.bin", Path("a.bin"), 60)
        self.assertNotIn("--show-progress", wget_cmd)

    def test_hls_detection(self):
        self.assertTrue(is_hls_url("https://cdn.example.com/video/index.m3u8?token=abc"))
        self.assertFalse(is_hls_url("https://cdn.example.com/video/file.bin"))

    def test_html_error_page_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "err.bin"
            bad.write_bytes(b"<!DOCTYPE html><html><body>403 Forbidden</body></html>")
            ok, err = validate_downloaded_payload(bad)
            self.assertFalse(ok)
            self.assertIn("HTML", err or "")

            good = Path(tmp) / "ok.bin"
            good.write_bytes(b"\x00\x01\x02\x03" * 100)
            ok2, err2 = validate_downloaded_payload(good)
            self.assertTrue(ok2)
            self.assertIsNone(err2)

    def test_cleanup_removes_aria2_and_part_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "test.bin"
            dest.write_bytes(b"x")
            dest.with_name("test.bin.aria2").write_bytes(b"y")
            dest.with_name("test.bin.part").write_bytes(b"z")
            cleanup_download_artifacts(dest)
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_name("test.bin.aria2").exists())
            self.assertFalse(dest.with_name("test.bin.part").exists())

    async def test_missing_binary_returns_clean_failure_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out.bin"
            res = await run_single_http_engine(
                "wget",
                "https://example.com/a.bin",
                dest,
                timeout_sec=10,
            )
            # On environments without wget this must cleanly report error instead of raising FileNotFoundError
            if res["metrics"]["success"] is False:
                self.assertTrue(res["error"])

    async def test_large_stdout_subprocess_does_not_deadlock(self):
        from bench.http_bench import _run_subprocess_download

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out.bin"
            # Print 256 KiB (far larger than OS 64 KiB pipe buffer) and write binary output
            script = (
                "import sys, pathlib; "
                "sys.stdout.write('X' * 262144); sys.stdout.flush(); "
                f"pathlib.Path({str(dest)!r}).write_bytes(b'BIN' * 100)"
            )
            ok, size, elapsed, ttfb, samples, err = await _run_subprocess_download(
                [sys.executable, "-c", script],
                dest,
                timeout_sec=10,
                sample_interval_sec=0.25,
                cancel_event=None,
            )
            self.assertTrue(ok, err)
            self.assertEqual(size, 300)
            self.assertLess(elapsed, 8.0)


if __name__ == "__main__":
    unittest.main()
