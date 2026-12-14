"""Termux:API native Android notification wrapper with SQLite logging."""

from __future__ import annotations

import logging
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import transaction

logger = logging.getLogger("iqts.notifications")


def build_termux_notification_cmd(title: str, content: str, notif_id: str = "iqts_alert") -> list[str]:
    return [
        "termux-notification",
        "--id",
        notif_id,
        "--title",
        title,
        "--content",
        content,
    ]


def send_android_notification(
    title: str,
    content: str,
    db_path: Path | None = None,
    enabled: bool = True,
    notif_id: str = "iqts_alert",
) -> bool:
    """Send an Android notification via Termux:API if available; fail safely otherwise."""
    if not enabled:
        return False

    binary = shutil.which("termux-notification")
    status = "SKIPPED_NO_TERMUX_API"
    err_msg = None
    delivered = False

    if binary:
        cmd = build_termux_notification_cmd(title=title, content=content, notif_id=notif_id)
        try:
            subprocess.run(cmd, check=True, timeout=10, capture_output=True, text=True)
            status = "DELIVERED"
            delivered = True
        except Exception as exc:  # pragma: no cover
            status = "FAILED"
            err_msg = str(exc)
            logger.warning("termux-notification failed: %s", exc)

    if db_path is not None and db_path.exists():
        try:
            with transaction(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO notification_log
                    (channel, title, body, delivery_status, error_message, created_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (
                        "ANDROID_TERMUX",
                        title,
                        content,
                        status,
                        err_msg,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
        except Exception as exc:  # pragma: no cover
            logger.warning("Could not log notification: %s", exc)

    return delivered
