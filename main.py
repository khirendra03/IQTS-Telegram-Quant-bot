"""Entry point for IQTS Telegram Quant Assistant v1.1.0."""

from __future__ import annotations

import asyncio
import logging

from iqts.core.config import load_config
from iqts.core.heartbeat import record_heartbeat
from iqts.core.logging import setup_logging
from iqts.database.migrations import run_migrations
from iqts.notifications.termux import send_android_notification
from iqts.telegram.bot import create_application
from iqts.universe.security_master import seed_universe_from_config


def main() -> None:
    cfg = load_config(require_token=True)
    log_file = setup_logging(cfg.log_dir)
    logger = logging.getLogger("iqts.main")

    applied = run_migrations(cfg.db_path)
    if applied:
        logger.info("Applied SQLite migrations: %s", applied)

    if cfg.seed_universe:
        seeded = seed_universe_from_config(cfg.db_path, cfg.seed_universe)
        logger.info("Seeded %d instruments into Security Master.", seeded)

    record_heartbeat(cfg.db_path, note="STARTUP")

    send_android_notification(
        title="IQTS Online",
        content=f"IQTS v{cfg.version} started. Live execution disabled.",
        db_path=cfg.db_path,
        enabled=cfg.termux_notifications,
    )

    logger.info("Starting Telegram polling for %s v%s", cfg.app_name, cfg.version)
    app = create_application(cfg, log_file=log_file)
    asyncio.set_event_loop(asyncio.new_event_loop())
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
