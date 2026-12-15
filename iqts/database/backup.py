"""Online SQLite backup with SHA-256 verification and retention pruning."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import get_connection


@dataclass(frozen=True)
class BackupResult:
    backup_path: Path
    sha256: str
    size_bytes: int
    android_copy_path: Path | None = None
    pruned_local: int = 0


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def prune_old_backups(directory: Path, max_keep: int) -> int:
    """Delete oldest iqts_backup_*.db (+ .sha256) files beyond max_keep."""
    if max_keep <= 0 or not directory.exists():
        return 0
    backups = sorted(directory.glob("iqts_backup_*.db"))
    to_remove = backups[:-max_keep] if len(backups) > max_keep else []
    removed = 0
    for db_file in to_remove:
        sha_file = directory / f"{db_file.name}.sha256"
        db_file.unlink(missing_ok=True)
        sha_file.unlink(missing_ok=True)
        removed += 1
    return removed


def create_backup(
    db_path: Path,
    backup_dir: Path,
    android_backup_dir: Path | None = None,
    max_local_backups: int = 14,
    max_android_backups: int = 30,
) -> BackupResult:
    """Create a consistent online SQLite backup, prune old copies, and mirror to Android."""
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest = backup_dir / f"iqts_backup_{ts}.db"

    src_conn = get_connection(db_path)
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    digest = compute_sha256(dest)
    (backup_dir / f"{dest.name}.sha256").write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
    pruned_local = prune_old_backups(backup_dir, max_local_backups)

    android_copy: Path | None = None
    if android_backup_dir is not None and android_backup_dir.parent.exists():
        try:
            android_backup_dir.mkdir(parents=True, exist_ok=True)
            android_copy = android_backup_dir / dest.name
            shutil.copy2(dest, android_copy)
            prune_old_backups(android_backup_dir, max_android_backups)
        except OSError:
            android_copy = None

    return BackupResult(
        backup_path=dest,
        sha256=digest,
        size_bytes=dest.stat().st_size,
        android_copy_path=android_copy,
        pruned_local=pruned_local,
    )


def verify_backup_restore(backup_path: Path) -> bool:
    """Verify SHA-256 sidecar (if present), SQLite integrity_check, and core tables."""
    if not backup_path.exists():
        return False
    sha_file = backup_path.parent / f"{backup_path.name}.sha256"
    if sha_file.exists():
        expected = sha_file.read_text(encoding="utf-8").strip().split()[0]
        if compute_sha256(backup_path) != expected:
            return False

    conn = sqlite3.connect(str(backup_path))
    try:
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()
        if not integrity or str(integrity[0]).lower() != "ok":
            return False
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        return {"schema_migrations", "symbols"}.issubset(tables)
    except sqlite3.Error:
        return False
    finally:
        conn.close()
