import unittest

from bot import create_test_file, load_config, parse_bench_command


class ParseBenchCommandTests(unittest.TestCase):
    def test_parses_optional_runs_and_bot_username(self):
        self.assertEqual(parse_bench_command("/bench@UploadTestBot 12 3"), (12, 3))

    def test_defaults_to_one_run(self):
        self.assertEqual(parse_bench_command("/bench 5"), (5, 1))

    def test_rejects_out_of_range_size_and_runs(self):
        for command in ("/bench 0", "/bench 46", "/bench 5 4"):
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    parse_bench_command(command)


class ConfigTests(unittest.TestCase):
    def test_loads_required_values_and_default_api_url(self):
        config = load_config(
            {
                "BOT_TOKEN": "token",
                "API_ID": "123",
                "API_HASH": "hash",
                "ADMIN_USER_ID": "456",
            }
        )
        self.assertEqual(config.api_id, 123)
        self.assertEqual(config.admin_user_id, 456)
        self.assertEqual(config.bot_api_base_url, "https://api.telegram.org")

    def test_rejects_non_numeric_ids(self):
        with self.assertRaisesRegex(ValueError, "must be integers"):
            load_config(
                {
                    "BOT_TOKEN": "token",
                    "API_ID": "not-an-id",
                    "API_HASH": "hash",
                    "ADMIN_USER_ID": "456",
                }
            )


class TestFileTests(unittest.TestCase):
    def test_creates_exact_requested_size(self):
        from bot import MIB

        path = create_test_file(1)
        try:
            self.assertEqual(path.stat().st_size, MIB)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
