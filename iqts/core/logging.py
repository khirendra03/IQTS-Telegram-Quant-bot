"""Rotating file logging and recent log tailing for IQTS."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(log_dir: Path, level: int = logging.INFO) -> Path:
    """Configure root logger with console + rotating file output."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "iqts.log"

    root_logger = logging.getLogger("iqts")
    root_logger.setLevel(level)
    root_logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root_logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(fmt)
    root_logger.addHandler(stream_handler)

    return log_file


def read_recent_errors(log_file: Path, max_lines: int = 20) -> list[str]:
    """Return recent WARNING/ERROR/CRITICAL lines from iqts.log."""
    if not log_file.exists():
        return []
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    err_lines = [
        ln for ln in lines if ("| ERROR" in ln or "| WARNING" in ln or "| CRITICAL" in ln)
    ]
    return err_lines[-max_lines:]
