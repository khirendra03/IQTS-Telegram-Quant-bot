# Changelog

## [1.1.0] - 2026-12-15
### Added & Hardened
- **Runtime & Colab Support (`iqts.core.runtime`, `notebooks/IQTS_Colab_Launcher.ipynb`)**: Auto-detects Termux, Google Colab (with `/content/drive/MyDrive/IQTS` persistence), or local environments.
- **Point-in-Time Historical Universe (`009_v110_pit_universe_and_news_raw`)**: Added `universe_membership` table, `record_universe_membership()` / `get_universe_as_of()` helpers, and `universe_name` filtering in `run_portfolio_backtest()`.
- **Scheduler Stale-Lock Recovery**: `acquire_job_lock()` recovers stale `RUNNING` locks after `stale_after_minutes` and records `STALE_LOCK_RECOVERED` in `audit_log`.
- **Normalized UTC RSS Dates**: `normalize_rss_pubdate()` converts RFC 2822 / ISO RSS dates to UTC ISO-8601 (storing `'UNKNOWN'` when missing/invalid instead of fabricating `now_utc`) and preserves `published_at_raw`.
- **P0 Follow-Up Hardening**: Strict exchange validation in `resolve_symbol_with_exchange()`, exchange-aware `execute_paper_sell()`, gap-aware & date-guarded `evaluate_open_paper_positions_eod()`, and `stressed_gap_risk_inr` on `RiskDecision`.
- **Version Consistency**: Unified version metadata (`1.1.0`) across `pyproject.toml`, `config/settings.yaml`, `iqts/__init__.py`, `main.py`, `install.sh`, and module docstrings.

## [0.6.0] - 2026-12-14
### Added
- SQLite migration `004_fundamentals_and_news`.
- Engine 7 (`iqts.engines.fundamentals`): 100-pt fundamental scoring, `INSUFFICIENT_DATA` completeness guard (<60%), Peter Lynch classification, and CSV importer.
- Engine 6 (`iqts.engines.news`): Google News RSS XML parser, deduplication, event classification, and rule-based sentiment (`NO_INDEPENDENT_ORDERS`).
- IQTS Master Stock Ranker (`iqts.engines.master_ranker`) blending Fundamental (25%) + Technical/Momentum (75%).
- Telegram commands `/fundamentals`, `/news`, `/sentiment`, and `/ranker`.
