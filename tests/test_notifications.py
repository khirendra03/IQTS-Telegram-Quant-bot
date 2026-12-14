import tempfile
import unittest
from pathlib import Path

from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.notifications.termux import build_termux_notification_cmd, send_android_notification


class TestNotifications(unittest.TestCase):
    def test_command_builder_and_fallback(self):
        cmd = build_termux_notification_cmd("IQTS Alert", "Test body")
        self.assertIn("termux-notification", cmd)
        self.assertIn("IQTS Alert", cmd)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            delivered = send_android_notification("Title", "Body", db_path=db_path, enabled=True)
            self.assertIsInstance(delivered, bool)
            conn = get_connection(db_path)
            rows = conn.execute("SELECT delivery_status FROM notification_log;").fetchall()
            conn.close()
            self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
