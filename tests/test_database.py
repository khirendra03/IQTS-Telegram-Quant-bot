import tempfile
import unittest
from pathlib import Path

from iqts.core.heartbeat import get_heartbeat_status, record_heartbeat
from iqts.database.backup import compute_sha256, create_backup
from iqts.database.connection import get_connection, is_unsafe_shared_storage
from iqts.database.migrations import run_migrations


class TestDatabase(unittest.TestCase):
    def test_migrations_wal_heartbeat_and_backup_pruning(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "iqts.db"
            backup_dir = tmp_path / "backups"

            applied_first = run_migrations(db_path)
            self.assertEqual(
                applied_first,
                ["001_initial_foundation_schema", "002_market_data_and_security_master", "003_paper_trading_and_risk", "004_fundamentals_and_news", "005_v061_hardening", "006_v070_foundation", "007_fo_bhavcopy_research", "008_watchlist_and_alerts", "009_v110_pit_universe_and_news_raw"],
            )
            self.assertEqual(run_migrations(db_path), [])

            record_heartbeat(db_path, "TEST_OK")
            hb_status, _ = get_heartbeat_status(db_path)
            self.assertEqual(hb_status, "OK")

            conn = get_connection(db_path)
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            conn.close()
            self.assertEqual(mode.lower(), "wal")
            self.assertEqual(fk, 1)

            for _ in range(4):
                res = create_backup(db_path, backup_dir, max_local_backups=2)
                self.assertEqual(res.sha256, compute_sha256(res.backup_path))

            remaining = list(backup_dir.glob("iqts_backup_*.db"))
            self.assertEqual(len(remaining), 2)

    def test_shared_storage_detection(self):
        self.assertTrue(is_unsafe_shared_storage(Path("/sdcard/iqts.db")))
        self.assertFalse(is_unsafe_shared_storage(Path("/tmp/iqts.db")))


if __name__ == "__main__":
    unittest.main()
