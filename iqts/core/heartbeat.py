"""Heartbeat recording and missed-job watchdog helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import get_connection, transaction


def record_heartbeat(db_path: Path, note: str = "OK") -> str:
    ts = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO system_events (event_type, severity, message, metadata_json, created_at_utc)
            VALUES (?, ?, ?, ?, ?);
            """,
            ("HEARTBEAT", "INFO", note, None, ts),
        )
    return ts


def get_heartbeat_status(db_path: Path, max_age_minutes: int = 35) -> tuple[str, str]:
    """Return (status_label, last_heartbeat_utc_or_none)."""
    if not db_path.exists():
        return "UNKNOWN", "None"
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT created_at_utc FROM system_events
            WHERE event_type = 'HEARTBEAT'
            ORDER BY id DESC LIMIT 1;
            """
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return "PENDING", "None"

    last_ts = str(row["created_at_utc"])
    dt = datetime.fromisoformat(last_ts)
    age_min = (datetime.now(timezone.utc) - dt).total_seconds() / 60.0
    if age_min > max_age_minutes:
        return f"STALE ({int(age_min)}m)", last_ts
    return "OK", last_ts
