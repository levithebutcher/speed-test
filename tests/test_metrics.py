import unittest

from bench.metrics import (
    MIB,
    bytes_to_mb_s,
    bytes_to_mbps,
    bytes_to_mib_s,
    compute_stability_score,
    format_bar,
    format_eta,
    format_size,
    percentile,
    summarize_transfer,
)
from bench.report import format_http_table, format_mtproto_table


class MetricsTests(unittest.TestCase):
    def test_unit_conversions_are_distinct_and_accurate(self):
        size = 100 * MIB  # 104,857,600 bytes
        self.assertAlmostEqual(bytes_to_mib_s(size, 10.0), 10.0, places=2)
        self.assertAlmostEqual(bytes_to_mb_s(size, 10.0), 10.48576, places=4)
        self.assertAlmostEqual(bytes_to_mbps(size, 10.0), 83.88608, places=4)

    def test_percentile_linear_interpolation(self):
        self.assertEqual(percentile([], 50), 0.0)
        self.assertEqual(percentile([5.0], 90), 5.0)
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0], 25), 17.5)
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0], 50), 25.0)

    def test_stability_score_penalizes_jitter_stalls_flood_and_retries(self):
        perfect = compute_stability_score(cov_pct=0.0, stalls=0, flood_wait_count=0, flood_wait_sec=0.0, retries=0)
        rough = compute_stability_score(cov_pct=40.0, stalls=2, flood_wait_count=1, flood_wait_sec=10.0, retries=1)
        self.assertEqual(perfect, 100.0)
        self.assertLess(rough, perfect)
        self.assertGreaterEqual(rough, 0.0)

    def test_summarize_transfer_computes_stalls_and_stats(self):
        samples = [
            [1.0, 5 * MIB, 5.0, 10.0, 100.0],   # warmup
            [2.0, 25 * MIB, 20.0, 20.0, 110.0],
            [3.0, 45 * MIB, 20.0, 22.0, 112.0],
            [4.0, 46 * MIB, 1.0, 12.0, 115.0],   # stall (< 20% of median 20.0)
            [5.0, 66 * MIB, 20.0, 25.0, 120.0],
        ]
        m = summarize_transfer(
            direction="upload",
            success=True,
            size_bytes=66 * MIB,
            elapsed_sec=5.0,
            samples=samples,
            ttfb_sec=0.35,
            flood_wait_count=1,
            flood_wait_sec=4.0,
            retries=0,
        )
        self.assertTrue(m.success)
        self.assertAlmostEqual(m.avg_mib_s, 13.2, places=1)
        self.assertEqual(m.stalls, 1)
        self.assertEqual(m.ram_peak_mb, 120.0)
        self.assertEqual(m.median_mib_s, 20.0)
        self.assertLess(m.stability_score, 90.0)

    def test_failed_transfer_zeroes_stability(self):
        m = summarize_transfer(direction="download", success=False, size_bytes=0, elapsed_sec=1.0, error="boom")
        self.assertFalse(m.success)
        self.assertEqual(m.stability_score, 0.0)
        self.assertEqual(m.error, "boom")

    def test_formatting_helpers_and_tables(self):
        self.assertEqual(format_size(2048), "2.0 KiB")
        self.assertEqual(format_eta(125), "2m 5s")
        self.assertIn("50%", format_bar(50))
        mt_table = format_mtproto_table([
            {
                "label": "wzgram [fast]",
                "upload": {"success": True, "avg_mib_s": 19.4, "stability_score": 96.0, "flood_wait_count": 0},
                "download": {"success": True, "avg_mib_s": 19.2, "stability_score": 95.0, "flood_wait_count": 0},
            },
            {
                "label": "broken",
                "upload": {"success": False},
                "download": {"success": False},
            },
        ])
        self.assertIn("wzgram [fast]", mt_table)
        self.assertIn("FAIL", mt_table)
        ht_table = format_http_table([
            {"label": "aria2c_cli (16c)", "metrics": {"success": True, "avg_mib_s": 55.2, "avg_mbps": 463.1, "elapsed_sec": 1.8, "stability_score": 92.0}},
        ])
        self.assertIn("aria2c_cli (16c)", ht_table)


if __name__ == "__main__":
    unittest.main()
