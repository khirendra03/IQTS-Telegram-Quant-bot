# IQTS Telegram Quant Assistant — Master Blueprint (v1.0 -> v2.0)

## 1. Confirmed v1.0 Architecture & Constraints
- **Architecture**: Modular monolith in Python 3.11+ (`iqts/` package), Termux-first on Android (no root).
- **Markets & Currency**: NSE + BSE, INR (`Asia/Kolkata` display, UTC storage).
- **Initial Capital Policy**: `₹20,000` starting capital, `₹2,000` reserve, max `2` positions, `₹9,000` max allocation per position, `0.75%` (`₹150`) max risk per trade, `1.5%` (`₹300`) aggregate stop-risk cap.
- **Eligibility Separation**: Cash swing trading is the initial paper-trading candidate. Intraday (`5m`/`15m`), options (`₹1L` gate), and futures (`₹3.5L` gate) remain research/paper-isolated until data, cost, and validation gates pass.
- **Live Execution**: Strictly disabled. No broker API, no order routing, no exchange website scraping.

## 2. Termux & Engineering Refinements Locked
1. **Prebuilt Scientific Packages**: Prefer Termux `pkg install python-numpy python-pandas` (or `proot-distro` Ubuntu) over source compilation via `pip`.
2. **SQLite WAL Safety**: Keep the live SQLite database inside Termux native `$HOME/.iqts/` (never on `/sdcard` FUSE shared storage); mirror verified backups to `/sdcard/IQTS_backups` with retention pruning.
3. **Single Event Loop**: Use `python-telegram-bot` v21+ built-in `JobQueue` for scheduled tasks and heartbeat monitoring rather than a separate `APScheduler` instance.
4. **Statutory Cost Versioning**: Date-version NSE/BSE statutory fees (FY 2026-27 NSE cash `0.00307%`, delivery STT, stamp duty, GST, and per-ISIN DP sell charge `₹15.93`) and enforce a `₹2,500` minimum economic exit threshold.
5. **Data Provenance**: Every bar/quote carries `provider`, `adjustment_status`, and `data_quality_status` before reaching any strategy engine.
