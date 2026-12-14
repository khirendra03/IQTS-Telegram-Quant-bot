# Changelog

## [0.5.0] - 2026-12-14
### Added
- Intraday indicator library (`iqts.indicators.intraday`): cumulative session `session_vwap` and `opening_range` (09:15–09:30 IST).
- `load_intraday_series()` in `iqts.data.reader` for `5m`/`15m` bars with demo-data isolation.
- Engine 2: Intraday ORB & VWAP Research Scanner (`iqts.engines.intraday`) with `NO_NEW_ENTRIES_NEAR_CLOSE` cutoff (`15:00 IST`), ATR stop-loss, and strict `RESEARCH_ONLY` isolation.
- Telegram `/intraday [5m|15m]` command.
