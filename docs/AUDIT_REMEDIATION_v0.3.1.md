# IQTS v0.3.1 — Audit Remediation Report

| Defect ID | Severity | Resolution in v0.3.1 |
| :--- | :--- | :--- |
| Bug 1 | Critical | `load_sample_data.py` writes to `iqts_demo.db`; `load_daily_series()` excludes `provider='synthetic_demo'` by default (`allow_demo=False`). |
| Bug 2 | Critical | Added `date_aligned_relative_strength()` in `iqts/indicators/technical.py` aligning stock and benchmark on matching trading dates. |
| Bug 3 | Critical | `swing.py` rejects candidates with `BENCHMARK_RS_UNAVAILABLE` when benchmark RS cannot be computed. |
| Bug 4 | High | Replaced `SELECT COUNT(*)` IDs with UUID-based `IQTS-YYYYMMDD-<HEX8>` + same-bar duplicate suppression. |
| Bug 6 | High | `bot.py` disables `persist_signals` in `read_only_mode` and guards all inline callbacks including `planned:*`. |
| Bug 8 | Medium | `momentum.py` returns `rs_126_pct=None` (`N/A`) instead of substituting absolute `r126`. |
| Bug 9 | Medium | `regime.py` reports `breadth_sample_size` and labels `<30` stocks `LIMITED_SAMPLE`. |
| Bug 10 | Medium | `swing.py` enforces `STALE_DATA` freshness gate against `latest_expected_trading_date()`. |
| Bug 11 | Medium | Removed unconditional `+10` 3R score bonus; replaced with ATR% stop-feasibility scoring. |
| Bug 12 | Medium | Removed `exec` in `run.sh` so `trap cleanup` always runs `termux-wake-unlock`. |
| Bug 13 | Medium | Unified version string to `0.3.1` across package, configs, and tests. |
