# Changelog

## [0.3.1] - 2026-12-14
### Fixed (Audited Remediation)
- **Demo Data Isolation**: `scripts/load_sample_data.py` now writes to `iqts_demo.db`; production `load_daily_series()` excludes `synthetic_demo` bars unless `allow_demo=True`.
- **Date-Aligned Relative Strength**: Added `date_aligned_relative_strength()` and enforced `BENCHMARK_RS_UNAVAILABLE` rejection in `swing.py` and `None` (`N/A`) in `momentum.py` when benchmark data is missing.
- **Freshness Gate & Signal Deduplication**: Added `STALE_DATA` rejection in `swing.py`, UUID-based signal IDs, same-candle duplicate suppression, and `Provider`/`Bar` metadata in `/swing` alerts.
- **Scoring & Config Honesty**: Replaced unconditional `+10` 3R points with ATR% volatility/stop feasibility scoring; set unimplemented v0.5+ engines to `enabled: false` in `config/strategies.yaml`.
- **Security & Termux**: Enforced `persist_signals=(not cfg.read_only_mode)`, guarded all callbacks, fixed `run.sh` wake-lock trap (`exec` removed), and bundled `scripts/fetch_real_data.py`.
