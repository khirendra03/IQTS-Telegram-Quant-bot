"""Runtime environment detection and storage path resolution for Termux, Colab, and Local."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RuntimePaths:
    env_name: str  # "TERMUX", "COLAB", or "LOCAL"
    db_path: Path
    backup_dir: Path
    android_backup_dir: Path
    log_dir: Path
    drive_persisted: bool = False


def detect_runtime_env() -> str:
    """Detect whether IQTS is running in COLAB, TERMUX, or LOCAL."""
    override = os.environ.get("IQTS_ENV", "").strip().upper()
    if override in {"COLAB", "TERMUX", "LOCAL"}:
        return override

    if (
        "COLAB_RELEASE_TAG" in os.environ
        or "COLAB_GPU" in os.environ
        or "google.colab" in sys.modules
        or (Path("/content").exists() and Path("/content/sample_data").exists())
    ):
        return "COLAB"

    prefix = os.environ.get("PREFIX", "")
    if "TERMUX_VERSION" in os.environ or prefix.startswith("/data/data/com.termux"):
        return "TERMUX"

    return "LOCAL"


def resolve_runtime_paths(
    env_name: str | None = None,
    drive_root: Path | None = None,
) -> RuntimePaths:
    """Resolve default DB, backup, and log paths for the active runtime environment."""
    env = (env_name or detect_runtime_env()).upper()
    if env == "COLAB":
        d_root = drive_root or Path("/content/drive/MyDrive")
        if d_root.exists():
            base = d_root / "IQTS"
            return RuntimePaths(
                env_name="COLAB",
                db_path=base / "iqts.db",
                backup_dir=base / "backups",
                android_backup_dir=base / "archive_backups",
                log_dir=base / "logs",
                drive_persisted=True,
            )
        base = Path("/content/iqts_data")
        return RuntimePaths(
            env_name="COLAB",
            db_path=base / "iqts.db",
            backup_dir=base / "backups",
            android_backup_dir=base / "archive_backups",
            log_dir=base / "logs",
            drive_persisted=False,
        )

    home_base = Path(os.path.expanduser("~/.iqts")).resolve()
    return RuntimePaths(
        env_name=env,
        db_path=home_base / "iqts.db",
        backup_dir=home_base / "backups",
        android_backup_dir=Path("/sdcard/IQTS_backups"),
        log_dir=home_base / "logs",
        drive_persisted=False,
    )
