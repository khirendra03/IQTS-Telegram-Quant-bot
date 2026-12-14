# Changelog

## [0.2.1] - 2026-12-14
### Fixed (Termux & Python 3.14 Compatibility)
- Added `asyncio.set_event_loop(asyncio.new_event_loop())` in `main.py` for Python 3.14+ compatibility with `python-telegram-bot`.
- Added `tzdata>=2024.1` to `requirements.txt` and `pyproject.toml`, plus a safe `IST` (`UTC+05:30`) fallback in `iqts.data.calendar` and `iqts.telegram.bot`.
- Updated `install.sh` to skip `pip install --upgrade pip` on Termux and fall back cleanly to Termux `$PREFIX` Python when `venv`/`ensurepip` is unavailable.

## [0.2.0] - 2026-12-13
### Added (v0.1.1 Hardening + v0.2 Market Data Infrastructure)
- Per-user Telegram command rate limiting (`UserRateLimiter`).
- Supervised Termux runner (`scripts/run_supervised.sh`) with exponential backoff and `scripts/termux_boot_iqts.sh`.
- Backup retention pruning (`max_local_backups`, `max_android_backups`).
- `JobQueue` heartbeat watchdog (`iqts.core.heartbeat`) surfaced in `/status`.
- SQLite migration `002_market_data_and_security_master` (`symbols`, `market_bars`, `market_quotes`, `corporate_actions`, `exchange_holidays`).
- Canonical NSE/BSE Security Master (`iqts.universe.security_master`) with ISIN deduplication and CSV/YAML seeding.
- NSE/BSE holiday & IST trading session calendar (`iqts.data.calendar`).
- OHLCV Data-Quality Engine (`iqts.data.validator`) enforcing OHLC bounds, duplicate removal, holiday checks, and `ADJUSTED`/`UNADJUSTED` separation.
- Permitted CSV OHLCV importer (`iqts.data.providers.csv_importer`) and optional `yfinance` research adapter.
- Telegram `/calendar` and `/universe` commands plus dashboard/handler tests.

## [0.1.0] - 2026-12-13
### Added
- Termux-first foundation, SQLite WAL + migrations, allowlist auth, Termux:API notifications, and core Telegram commands.
