import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config


class TestConfig(unittest.TestCase):
    def test_load_default_config(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        self.assertEqual(cfg.version, "0.7.0")
        self.assertFalse(cfg.live_execution_enabled)
        self.assertEqual(cfg.rate_limit_seconds, 1.0)
        self.assertIn("2026-01-26", cfg.holidays)
        self.assertGreaterEqual(len(cfg.seed_universe), 5)

    def test_require_token_rejects_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("TELEGRAM_BOT_TOKEN=replace_with_your_bot_token\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_dir=Path("config"), env_file=env_path, require_token=True)


if __name__ == "__main__":
    unittest.main()
