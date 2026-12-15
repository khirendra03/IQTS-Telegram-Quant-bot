"""SQLite connection management with WAL mode and Termux storage safety checks."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

logger = logging.getLogger("iqts.database")


def is_unsafe_shared_storage(db_path: Path) -> bool:
    """Warn if DB is placed on Android FUSE shared storage where WAL locking can fail."""
    resolved = str(db_path.resolve())
    return resolved.startswith("/sdcard") or "/storage/emulated/" in resolved


def get_connection(db_path: Path, timeout_ms: int = 5000) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode and foreign keys."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if is_unsafe_shared_storage(db_path):
        logger.warning(
            "Database path %s is on Android shared storage; WAL locking may fail. "
            "Move IQTS_DB_PATH into Termux $HOME.",
            db_path,
        )

    conn = sqlite3.connect(str(db_path), timeout=timeout_ms / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute(f"PRAGMA busy_timeout={int(timeout_ms)};")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def transaction(
    db_path: Path,
    timeout_ms: int = 5000,
    immediate: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Transactional context manager that commits on success and rolls back on error."""
    conn = get_connection(db_path, timeout_ms=timeout_ms)
    try:
        conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
