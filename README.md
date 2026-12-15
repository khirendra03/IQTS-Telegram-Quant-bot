# IQTS Telegram Quant Assistant (v0.8.0)

Termux-first quantitative research, event-driven backtesting, signal-generation, and paper-trading platform for Indian markets (**NSE + BSE**, `INR`, `Asia/Kolkata`), controlled via a private single-owner Telegram bot.

> **Compliance & Execution Boundary:** `live_execution_enabled` is strictly `false`. IQTS performs zero broker connectivity and zero automated order routing.

## Quick Start (Termux / Linux)

```bash
bash install.sh
nano .env   # Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS
bash scripts/run_supervised.sh
```

## Market Data Sources
- **NSE CM-UDiFF Common Bhavcopy (`.csv.zip`)**: Official exchange EOD closes via `/importudiff <zip_path>` (in-memory ZIP parsing, SHA-256 provenance, `EQ` series filter).
- **BSE Equity Bhavcopy (`.csv` / `.zip`)**: Official BSE EOD closes via `/importbse <path>` (`exchange='BSE'`, isolated from NSE records).
- **Yahoo Chart & Google Sheets (`=GOOGLEFINANCE`)**: Research sync via `/syncdata` (proportional OHLC adjustment scaling, `.NS`/`.BO` routing).
- **Synthetic Demo Data (Testing Only)**: Isolated in `iqts_demo.db` (`python3 scripts/load_sample_data.py`), never mixed into production scans.

## Telegram Commands (v0.8.0)
- **System & Diagnostics**: `/start`, `/help`, `/status`, `/health` (DB integrity, backup restore check, import & job provenance, disk free), `/calendar`, `/universe`, `/settings`, `/logs`, `/backup`
- **Data Ingestion**: `/syncdata`, `/importudiff <zip_path>`, `/importbse <path>`
- **Scanners & Backtesting**: `/regime`, `/swing` (paginated with signal drill-down & evidence), `/momentum`, `/top10`, `/scan`, `/backtest [DAYS]`, `/intraday [5m|15m]` (`RESEARCH_ONLY`)
- **Fundamentals, News & Ranker**: `/fundamentals <SYMBOL>`, `/news [SYMBOL]`, `/sentiment`, `/ranker`
- **Paper Trading & Risk**: `/portfolio`, `/positions`, `/pnl`, `/risk`, `/journal`, `/paperbuy SYMBOL [ENTRY SL TARGET]`, `/papersell SYMBOL [QTY]`

## Holiday-Aware Automated Schedule (IST)
- `08:45 IST`: Pre-market data sync (trading days)
- `12:30 IST`: Intraday ORB/VWAP research check (`RESEARCH_ONLY`)
- `16:15 IST`: EOD data synchronization (trading days)
- `16:30 IST`: EOD signal digest (gated on validated EOD data for today)
- `Sunday 18:00 IST`: Weekly review
