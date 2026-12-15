"""Holiday-aware JobQueue market-session scheduler and /health diagnostics (v1.1.0)."""

from __future__ import annotations

import shutil
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from iqts.core.config import IQTSConfig
from iqts.core.heartbeat import get_heartbeat_status
from iqts.data.calendar import IST, is_trading_day, latest_expected_trading_date
from iqts.database.backup import compute_sha256, verify_backup_restore
from iqts.database.connection import get_connection, transaction


def acquire_job_lock(
    db_path: Path,
    job_name: str,
    run_date_ist: str,
    stale_after_minutes: int = 30,
) -> bool:
    """Acquire idempotent daily job lock in SQLite, recovering stale RUNNING locks."""
    now_dt = datetime.now(timezone.utc)
    now_utc = now_dt.isoformat()
    with transaction(db_path, immediate=True) as conn:
        existing = conn.execute(
            "SELECT status, started_at_utc FROM job_runs WHERE job_name = ? AND run_date_ist = ?;",
            (job_name, run_date_ist),
        ).fetchone()
        if existing:
            st = str(existing["status"])
            if st == "COMPLETED":
                return False
            if st == "RUNNING":
                started_raw = str(existing["started_at_utc"] or "")
                is_stale = False
                if started_raw:
                    try:
                        started_dt = datetime.fromisoformat(started_raw)
                        if started_dt.tzinfo is None:
                            started_dt = started_dt.replace(tzinfo=timezone.utc)
                        if (now_dt - started_dt) >= timedelta(minutes=stale_after_minutes):
                            is_stale = True
                    except Exception:
                        is_stale = True
                if not is_stale:
                    return False
                conn.execute(
                    """
                    INSERT INTO audit_log (actor_user_id, action, status, details, created_at_utc)
                    VALUES (NULL, 'STALE_LOCK_RECOVERED', 'RECOVERED', ?, ?);
                    """,
                    (f"Recovered stale RUNNING lock for {job_name} on {run_date_ist} (started {started_raw})", now_utc),
                )
        conn.execute(
            """
            INSERT INTO job_runs (job_name, run_date_ist, status, details, started_at_utc, finished_at_utc)
            VALUES (?, ?, 'RUNNING', '', ?, NULL)
            ON CONFLICT(job_name, run_date_ist) DO UPDATE SET
                status = 'RUNNING',
                started_at_utc = excluded.started_at_utc,
                finished_at_utc = NULL;
            """,
            (job_name, run_date_ist, now_utc),
        )
    return True


def complete_job_run(db_path: Path, job_name: str, run_date_ist: str, status: str, details: str = "") -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            UPDATE job_runs
            SET status = ?, details = ?, finished_at_utc = ?
            WHERE job_name = ? AND run_date_ist = ?;
            """,
            (status, details, now_utc, job_name, run_date_ist),
        )


def eod_data_ready_for_date(db_path: Path, target_date: date) -> bool:
    """Return True if validated 1d market_bars exist for target_date (IST)."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT market_timestamp_utc FROM market_bars
            WHERE timeframe = '1d' AND provider != 'synthetic_demo'
            ORDER BY market_timestamp_utc DESC
            LIMIT 25;
            """
        ).fetchall()
    finally:
        conn.close()
    for r in rows:
        bar_date = datetime.fromisoformat(str(r["market_timestamp_utc"])).astimezone(IST).date()
        if bar_date == target_date:
            return True
    return False


def should_run_market_job(
    job_name: str,
    now_ist: datetime,
    holidays: dict[str, str] | None = None,
    db_path: Path | None = None,
) -> tuple[bool, str]:
    """Central holiday & data-readiness gate for scheduled market jobs."""
    today = now_ist.date()
    if job_name == "weekly_review":
        if today.weekday() != 6:
            return False, "NOT_SUNDAY"
        return True, "READY"

    if not is_trading_day(today, holidays):
        return False, "EXCHANGE_HOLIDAY_OR_WEEKEND"

    if job_name == "eod_signal_digest" and db_path is not None:
        if not eod_data_ready_for_date(db_path, today):
            return False, "EOD_DATA_NOT_READY"

    return True, "READY"


def format_health_report(cfg: IQTSConfig) -> str:
    """Comprehensive /health diagnostics covering DB, backups, imports, jobs, and disk."""
    db_ok = False
    integrity_msg = "MISSING"
    last_imports: list[str] = []
    recent_jobs: list[str] = []
    failed_jobs = 0
    hb_status, _ = get_heartbeat_status(cfg.db_path)

    if cfg.db_path.exists():
        conn = get_connection(cfg.db_path)
        try:
            chk = conn.execute("PRAGMA integrity_check;").fetchone()
            integrity_msg = str(chk[0]) if chk else "UNKNOWN"
            db_ok = integrity_msg.lower() == "ok"

            imp_rows = conn.execute(
                """
                SELECT provider, exchange, MAX(imported_at_utc) AS last_ts, SUM(records_saved) AS saved
                FROM data_imports
                GROUP BY provider, exchange
                ORDER BY last_ts DESC;
                """
            ).fetchall()
            for r in imp_rows:
                last_imports.append(f"  {r['provider']} ({r['exchange']}): {str(r['last_ts'])[:16]} ({r['saved']} rows)")

            job_rows = conn.execute(
                """
                SELECT job_name, run_date_ist, status
                FROM job_runs
                ORDER BY started_at_utc DESC
                LIMIT 5;
                """
            ).fetchall()
            for r in job_rows:
                recent_jobs.append(f"  {r['job_name']} [{r['run_date_ist']}]: {r['status']}")
            f_row = conn.execute("SELECT COUNT(*) FROM job_runs WHERE status = 'FAILED';").fetchone()
            failed_jobs = int(f_row[0]) if f_row else 0
        finally:
            conn.close()

    backup_line = "None"
    restore_ok = "N/A"
    if cfg.backup_dir.exists():
        backups = sorted(cfg.backup_dir.glob("iqts_backup_*.db"))
        if backups:
            latest = backups[-1]
            sha = compute_sha256(latest)[:12]
            backup_line = f"{latest.name} (sha256:{sha}...)"
            restore_ok = "PASS" if verify_backup_restore(latest) else "FAIL"

    usage = shutil.disk_usage(cfg.db_path.parent if cfg.db_path.parent.exists() else Path("."))
    free_mb = round(usage.free / (1024 * 1024), 1)
    expected_td = latest_expected_trading_date(holidays=cfg.holidays)

    lines = [
        f"IQTS HEALTH DIAGNOSTICS (v{cfg.version})",
        f"Execution Mode: LIVE_DISABLED | Read-Only: {'ON' if cfg.read_only_mode else 'OFF'}",
        f"DB Integrity: {'OK' if db_ok else 'ERROR'} ({integrity_msg}) | Heartbeat: {hb_status}",
        f"Latest Backup: {backup_line}",
        f"Backup Restore Check: {restore_ok}",
        f"Disk Free: {free_mb} MB | Expected Trading Date: {expected_td.isoformat()}",
        f"Failed Jobs Count: {failed_jobs}",
    ]
    if last_imports:
        lines.append("Data Imports:")
        lines.extend(last_imports)
    else:
        lines.append("Data Imports: None recorded yet")
    if recent_jobs:
        lines.append("Recent Scheduled Jobs:")
        lines.extend(recent_jobs)
    return "\n".join(lines)
