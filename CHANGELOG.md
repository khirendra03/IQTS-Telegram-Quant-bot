# Changelog

## [0.3.0] - 2026-12-14
### Added
- Pure-Python technical indicator library (`iqts.indicators.technical`): `sma`, `ema`, `rsi`, `atr`, `prior_donchian_high`, `relative_volume`, `period_return`, `relative_strength_excess`, `realized_volatility_annualized`.
- Validated daily bar reader (`iqts.data.reader`) enforcing strict `ADJUSTED`/`UNADJUSTED` separation.
- Market-Regime Detection Engine (`iqts.engines.regime`) classifying `BULLISH`, `BEARISH`, `SIDEWAYS`, `HIGH_VOLATILITY`, and `INSUFFICIENT_DATA`.
- Engine 1: Cash Swing Breakout & 126d Relative Strength scanner (`iqts.engines.swing`) with 2x ATR14 stop-loss, 3R target, 100-point quality score, and SQLite `signals` + `signal_events` persistence.
- Engine 3: 100-point Momentum & Breakout universe ranker (`iqts.engines.momentum`) with sector strength ranking.
- Telegram commands `/regime`, `/swing`, `/momentum`, `/top10`, and `/scan`.
- Synthetic demo loader (`scripts/load_sample_data.py`) for immediate scanner testing.
