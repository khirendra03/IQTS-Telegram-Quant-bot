# Changelog

## [0.6.0] - 2026-12-14
### Added
- SQLite migration `004_fundamentals_and_news`.
- Engine 7 (`iqts.engines.fundamentals`): 100-pt fundamental scoring, `INSUFFICIENT_DATA` completeness guard (<60%), Peter Lynch classification, and CSV importer.
- Engine 6 (`iqts.engines.news`): Google News RSS XML parser, deduplication, event classification, and rule-based sentiment (`NO_INDEPENDENT_ORDERS`).
- IQTS Master Stock Ranker (`iqts.engines.master_ranker`) blending Fundamental (25%) + Technical/Momentum (75%).
- Telegram commands `/fundamentals`, `/news`, `/sentiment`, and `/ranker`.
