# IQTS Telegram Quant Assistant (v0.3.0)

Termux-first quantitative research and paper-trading platform for Indian markets (NSE/BSE), controlled via a private Telegram bot.

## Quick Start (Termux / Linux)

```bash
bash install.sh
nano .env   # Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS
# Optional: load synthetic demo data to test /regime, /swing, /momentum right away:
python3 scripts/load_sample_data.py
bash scripts/run_supervised.sh
```

## v0.3.0 Commands
- `/status` — System health, heartbeat, data freshness, and signal counts
- `/regime` — Nifty 50 market regime, EMA200, breadth, and volatility
- `/swing` — Cash Swing Breakout + 126d Relative Strength scanner
- `/momentum` / `/top10` — 100-point Momentum & Sector Strength ranking
- `/scan` — Combined regime, swing, and momentum summary
