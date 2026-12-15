import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config
from iqts.core.heartbeat import record_heartbeat
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import seed_universe_from_config


class TestTelegramDashboard(unittest.TestCase):
    def test_dashboard_formatting_without_network(self):
        try:
            from iqts.telegram.bot import format_status_dashboard
        except ImportError:
            self.skipTest("python-telegram-bot not installed in sandbox environment")

        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            record_heartbeat(db_path, "TEST")

            test_cfg = type(cfg)(**{**cfg.__dict__, "db_path": db_path})
            text = format_status_dashboard(test_cfg)
            self.assertIn(f"IQTS SYSTEM STATUS (v{cfg.version})", text)
            self.assertIn("Database: HEALTHY", text)
            self.assertIn("Heartbeat: OK", text)
            self.assertIn("Live Execution: DISABLED", text)


if __name__ == "__main__":
    unittest.main()
