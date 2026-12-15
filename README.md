# IQTS Telegram Quant Assistant (v1.1.0)

Termux-first quantitative research, event-driven backtesting, signal-generation, and paper-trading platform for Indian markets (**NSE + BSE**, `INR`, `Asia/Kolkata`), controlled via a private single-owner Telegram bot with mobile-first HTML cards.

> **Compliance & Execution Boundary:** `live_execution_enabled` is strictly `false`. IQTS performs zero broker connectivity and zero automated order routing. Intraday and F&O modules are strictly `RESEARCH_ONLY`.

## Quick Start (Termux / Linux)

```bash
bash install.sh
nano .env   # Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS
bash scripts/run_supervised.sh
```

Google Colab Launcher (with Google Drive persistence): `notebooks/IQTS_Colab_Launcher.ipynb`

Optional Read-Only Local Web Dashboard (`http://127.0.0.1:8765`):

```bash
python3 -m scripts.run_dashboard
```

## Market Data Sources
- **NSE CM-UDiFF Common Bhavcopy (`.csv.zip`)**: Official exchange EOD closes via `/importudiff <zip_path>` (in-memory ZIP parsing, SHA-256 provenance, `EQ` series filter).
- **NSE F&O UDiFF Bhavcopy (`.csv` / `.zip`)**: Official derivatives OI/PCR/Max-Pain research via `/importfo <zip_path>` and `/fo <SYMBOL>` (`RESEARCH_ONLY`).
- **BSE Equity Bhavcopy (`.csv` / `.zip`)**: Official BSE EOD closes via `/importbse <path>` (`exchange='BSE'`, isolated from NSE records).
- **Yahoo Chart & Google Sheets (`=GOOGLEFINANCE`)**: Research sync via `/syncdata` (proportional OHLC adjustment scaling, `.NS`/`.BO` routing).
- **Synthetic Demo Data (Testing Only)**: Isolated in `iqts_demo.db` (`python3 -m scripts.load_sample_data`), never mixed into production scans.

## Telegram Commands (v1.1.0)
- **System & Diagnostics**: `/start`, `/help`, `/status`, `/health`, `/calendar`, `/universe`, `/settings`, `/logs`, `/backup`
- **Data Ingestion**: `/syncdata`, `/importudiff <zip_path>`, `/importbse <path>`, `/importfo <zip_path>`
- **Scanners, Breadth & Backtesting**: `/regime`, `/breadth`, `/swing` (paginated HTML cards with Approve/Reject & Paper Buy), `/momentum`, `/top10`, `/scan`, `/backtest [DAYS]`, `/walkforward [TRAIN] [TEST]`, `/intraday [5m|15m]` (`RESEARCH_ONLY`)
- **Fundamentals, News, Ranker & F&O**: `/fundamentals <SYMBOL>`, `/news [SYMBOL]`, `/sentiment`, `/ranker`, `/fo <SYMBOL>` (`RESEARCH_ONLY`)
- **Watchlist & Price Alerts**: `/watch [SYMBOL] [NOTE]`, `/unwatch <SYMBOL>`, `/alert <SYMBOL> <ABOVE|BELOW> <PRICE>`, `/alerts`, `/delalert <ALERT_ID>`
- **Signal Lifecycle & Paper Trading**: `/approve <SIGNAL_ID>`, `/reject <SIGNAL_ID> [REASON]`, `/portfolio`, `/positions`, `/pnl`, `/risk`, `/journal`, `/exportcsv`, `/paperbuy SYMBOL [ENTRY SL TARGET]`, `/papersell SYMBOL [QTY]`
