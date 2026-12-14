# IQTS Telegram Quant Assistant (v0.2.0)

Termux-first quantitative research and paper-trading platform for Indian markets (NSE/BSE), controlled via a private Telegram bot.

## Quick Start (Termux / Linux)

```bash
bash install.sh
nano .env   # Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS
bash scripts/run_supervised.sh
```

## v0.2.0 Scope
- **Implemented**: Termux foundation + supervised runner + rate limiting + backup rotation + heartbeat watchdog + canonical NSE/BSE Security Master (`symbols`) + IST exchange calendar + OHLCV Data-Quality Engine + CSV OHLCV importer + `/calendar` and `/universe` Telegram commands.
- **Planned (v0.3+)**: Indicator library & Swing/Momentum scanners (`v0.3`), Risk & Paper Broker (`v0.4`), remaining research engines (`v0.5-v0.7`), Backtesting (`v0.8`).
