# Changelog

## [0.4.0] - 2026-12-14
### Added
- SQLite migration `003_paper_trading_and_risk` (`paper_account`, `paper_fills`, `trade_history`, `risk_snapshots`) with integer-paise accounting.
- FY 2026-27 Indian equity delivery statutory cost model (`iqts.execution.charges`) including STT, NSE cash fee (`0.00307%`), SEBI fee, stamp duty, GST, and `₹15.93` DP sell charge.
- Portfolio Risk Manager (`iqts.risk.manager`) enforcing `₹20,000` capital policy (`0.75%`/`₹150` risk per trade, `₹9,000` allocation cap, `₹2,000` cash reserve, `1.5%`/`₹300` aggregate cap, max `2` positions, duplicate block, and 60-day Pearson correlation gate).
- Atomic Paper Broker (`iqts.execution.paper_broker`) and Portfolio Ledger (`iqts.portfolio.ledger`) supporting full and partial exits without cost-basis corruption.
- Dual Market Data Sync (`iqts.data.providers.sync_service` + `google_finance_csv.py`) supporting Yahoo Chart JSON and Google Sheets `=GOOGLEFINANCE()` CSV URLs.
- Telegram commands `/portfolio`, `/positions`, `/pnl`, `/risk`, `/journal`, `/paperbuy`, `/papersell`, and `/syncdata`.
