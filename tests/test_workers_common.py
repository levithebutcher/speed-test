import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "workers"))

import _common  # noqa: E402
import pyrogram_family  # noqa: E402
from bench.config import ConfigError, load_settings  # noqa: E402
from bench.testfile import create_seed_file  # noqa: E402


class WorkersAndConfigTests(unittest.TestCase):
    def test_build_auth_handles_kurigram_wzgram_and_hydrogram_signatures(self):
        class KurigramAuth:
            def __init__(self, client, dc_id, server_address, port, test_mode):
                self.args = (client, dc_id, server_address, port, test_mode)

        class WzgramAuth:
            def __init__(self, client, dc_id, test_mode, server_address=None, port=None):
                self.args = (client, dc_id, test_mode, server_address, port)

        class HydrogramAuth:
            def __init__(self, client, dc_id, test_mode):
                self.args = (client, dc_id, test_mode)

        k = pyrogram_family._build_auth(KurigramAuth, "app", 5, "91.108.56.165", 443)
        self.assertEqual(k.args, ("app", 5, "91.108.56.165", 443, False))

        w = pyrogram_family._build_auth(WzgramAuth, "app", 5, "91.108.56.130", 443)
        self.assertEqual(w.args, ("app", 5, False, "91.108.56.130", 443))

        h = pyrogram_family._build_auth(HydrogramAuth, "app", 5, "91.108.56.165", 443)
        self.assertEqual(h.args, ("app", 5, False))

    def test_patch_initial_dc_skips_missing_server_address_and_port(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        storage = SimpleNamespace(
            open=AsyncMock(),
            test_mode=AsyncMock(return_value=None),
            auth_key=AsyncMock(return_value=None),
            user_id=AsyncMock(return_value=None),
            is_bot=AsyncMock(return_value=None),
            api_id=AsyncMock(),
            dc_id=AsyncMock(),
            date=AsyncMock(),
        )
        # Note: NO server_address / port methods (matches PyrogramMod MemoryStorage!)
        app = SimpleNamespace(api_id=123, storage=storage, load_session=AsyncMock())

        class FakeAuth:
            def __init__(self, client, dc_id, test_mode):
                self.args = (client, dc_id, test_mode)

            async def create(self):
                return b"key"

        fake_auth_mod = SimpleNamespace(Auth=FakeAuth)
        with patch.object(pyrogram_family.importlib, "import_module", return_value=fake_auth_mod):
            pyrogram_family._patch_initial_dc("pyrogram", app, 5)
            asyncio.run(app.load_session())

        storage.dc_id.assert_awaited_with(5)
        storage.auth_key.assert_awaited_with(b"key")

    def test_parse_message_link_variants(self):
        self.assertEqual(_common.parse_message_link("https://t.me/c/1234567890/42"), (-1001234567890, 42))
        self.assertEqual(_common.parse_message_link("https://t.me/c/1234567890/99/42"), (-1001234567890, 42))
        self.assertEqual(_common.parse_message_link("https://t.me/my_channel/105"), ("my_channel", 105))
        self.assertEqual(_common.parse_message_link("https://t.me/my_channel/7/105"), ("my_channel", 105))
        with self.assertRaises(ValueError):
            _common.parse_message_link("https://example.com/c/123/4")

    def test_sampler_tracks_flood_waits_and_retries(self):
        sampler = _common.TransferSampler("upload", 1024 * 1024, sample_interval_sec=0.25)
        sampler.record_flood_wait(3.5)
        sampler.record_retry("ConnectionResetError")
        sampler.update(512 * 1024, force=True)
        out = sampler.finish(1024 * 1024)
        self.assertEqual(out["flood_wait_count"], 1)
        self.assertAlmostEqual(out["flood_wait_sec"], 3.5)
        self.assertEqual(out["retries"], 1)
        self.assertEqual(out["size_bytes"], 1024 * 1024)
        self.assertGreaterEqual(len(out["samples"]), 1)

    def test_config_raises_clear_error_instead_of_sys_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_env = Path(tmp) / ".env"
            empty_env.write_text("", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ConfigError):
                    load_settings(env_file=empty_env)

    def test_config_accepts_owner_id_alias_and_clamps_aria2(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "API_ID=123\nAPI_HASH=abc\nBOT_TOKEN=123456:TOKEN_XYZ_123\n"
                "OWNER_ID=999\nDEFAULT_ARIA2_CONNECTIONS=32\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                s = load_settings(env_file=env_file)
            self.assertEqual(s.admin_id, 999)
            self.assertEqual(s.bench_chat_id, 999)
            self.assertEqual(s.default_aria2_connections, 16)
            self.assertTrue(s.is_allowed(999))
            self.assertFalse(s.is_allowed(111))
            self.assertNotIn("TOKEN_XYZ_123", s.masked_summary())

    def test_create_seed_file_reuses_matching_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "seed.bin"
            create_seed_file(p, size_mb=1, min_free_gb=0.05)
            self.assertEqual(p.stat().st_size, 1024 * 1024)
            mtime = p.stat().st_mtime_ns
            create_seed_file(p, size_mb=1, min_free_gb=0.05, reuse=True)
            self.assertEqual(p.stat().st_mtime_ns, mtime)


if __name__ == "__main__":
    unittest.main()
