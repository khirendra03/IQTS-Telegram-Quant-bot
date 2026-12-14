import tempfile
import unittest
from pathlib import Path

from iqts.core.config import IQTSConfig
from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.security.auth import (
    UserRateLimiter,
    is_authorized_user,
    is_command_allowed,
    record_audit_event,
)


def _make_cfg(db_path: Path, read_only: bool = False) -> IQTSConfig:
    return IQTSConfig(
        app_name="IQTS",
        version="0.2.1",
        timezone="Asia/Kolkata",
        live_execution_enabled=False,
        telegram_bot_token="dummy",
        allowed_user_ids=frozenset({111222333}),
        db_path=db_path,
        backup_dir=db_path.parent / "backups",
        android_backup_dir=db_path.parent / "android_backups",
        log_dir=db_path.parent / "logs",
        read_only_mode=read_only,
        termux_notifications=False,
        read_only_commands=frozenset({"/start", "/status"}),
        restricted_commands=frozenset({"/backup", "/settings"}),
    )


class TestSecurity(unittest.TestCase):
    def test_allowlist_rate_limit_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)

            cfg = _make_cfg(db_path, read_only=False)
            limiter = UserRateLimiter(cooldown_seconds=5.0)
            self.assertTrue(is_authorized_user(111222333, cfg))
            self.assertFalse(is_authorized_user(999999, cfg))
            self.assertEqual(is_command_allowed("/backup", 111222333, cfg, limiter), (True, "ALLOWED"))
            self.assertEqual(is_command_allowed("/backup", 111222333, cfg, limiter), (False, "RATE_LIMITED"))

            ro_cfg = _make_cfg(db_path, read_only=True)
            self.assertEqual(
                is_command_allowed("/backup", 111222333, ro_cfg),
                (False, "READ_ONLY_MODE_RESTRICTED"),
            )

            record_audit_event(db_path, 999999, "/start", "UNAUTHORIZED_USER")
            conn = get_connection(db_path)
            count = conn.execute("SELECT COUNT(*) FROM audit_log;").fetchone()[0]
            conn.close()
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
