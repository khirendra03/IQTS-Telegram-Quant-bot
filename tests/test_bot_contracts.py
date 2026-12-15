"""End-to-end contract tests for Telegram bot formatters and defensive symbol resolution."""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.engines.master_ranker import run_master_ranker
from iqts.engines.momentum import run_momentum_ranker
from iqts.engines.news import fetch_google_news_rss
from iqts.engines.regime import assess_market_regime
from iqts.engines.swing import run_swing_scan
from iqts.execution.paper_broker import execute_paper_buy
from iqts.portfolio.ledger import get_portfolio_summary
from iqts.telegram.formatters import (
    format_momentum_text,
    format_portfolio_text,
    format_positions_text,
    format_ranker_text,
    format_regime_text,
    format_risk_text,
    format_scan_text,
)
from iqts.universe.security_master import list_instruments, resolve_symbol, seed_universe_from_config
from scripts.load_sample_data import generate_synthetic_bars


class TestBotContracts(unittest.TestCase):
    def _populate_db(self, db_path: Path, cfg) -> None:
        run_migrations(db_path)
        seed_universe_from_config(db_path, cfg.seed_universe)
        now_utc = datetime.now(timezone.utc).isoformat()
        with transaction(db_path) as conn:
            for idx, inst in enumerate(list_instruments(db_path, liquid_only=True)):
                drift = 0.0018 if inst.instrument_type == "INDEX" else (0.0025 if idx % 2 == 0 else -0.0005)
                brk = inst.instrument_type != "INDEX" and idx % 2 == 0
                bars = generate_synthetic_bars(
                    instrument_id=inst.instrument_id,
                    exchange=inst.exchange_primary,
                    start_price=22000.0 if inst.instrument_type == "INDEX" else 1000.0 + idx * 100.0,
                    daily_drift=drift,
                    breakout_last_bar=brk,
                    holidays=cfg.holidays,
                    trading_days=230,
                )
                for b in bars:
                    conn.execute(
                        """
                        INSERT INTO market_bars (
                            instrument_id, exchange, timeframe, market_timestamp_utc,
                            open, high, low, close, volume, currency,
                            adjustment_status, provider, data_quality_status,
                            data_quality_score, source_reference, retrieved_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            b.instrument_id,
                            b.exchange,
                            b.timeframe,
                            b.market_timestamp_utc.isoformat(),
                            b.open,
                            b.high,
                            b.low,
                            b.close,
                            b.volume,
                            b.currency,
                            b.adjustment_status,
                            b.provider,
                            "VALIDATED",
                            100,
                            b.source_reference,
                            now_utc,
                        ),
                    )

    def test_formatters_against_live_engine_and_ledger_dataclasses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "iqts.db"
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
            self._populate_db(db_path, cfg)

            # Defensive null/empty symbol resolution
            self.assertIsNone(resolve_symbol(db_path, None))
            self.assertIsNone(resolve_symbol(db_path, "   "))

            # Regime formatter
            reg = assess_market_regime(db_path, allow_demo=True)
            reg_txt = format_regime_text(reg)
            self.assertIn("MARKET REGIME:", reg_txt)
            self.assertIn("NIFTY50", reg_txt)

            # Momentum & scan formatters
            report = run_momentum_ranker(db_path, "NIFTY50", allow_demo=True)
            mom_txt = format_momentum_text(report)
            self.assertIn("TOP 10 MOMENTUM RANKING:", mom_txt)
            self.assertIn("/100", mom_txt)

            swing_cfg = cfg.strategies.get("engines", {}).get("swing_breakout_v1", {})
            _, cands = run_swing_scan(
                db_path, swing_cfg, cfg.holidays, persist_signals=True, allow_demo=True
            )
            scan_txt = format_scan_text(reg, cands, report)
            self.assertIn("FULL SCAN SUMMARY:", scan_txt)
            self.assertIn("Top 5 Momentum:", scan_txt)

            # Ranker formatter
            rows = run_master_ranker(db_path, allow_demo=True)
            rank_txt = format_ranker_text(rows)
            self.assertIn("MASTER MULTI-FACTOR RANKER", rank_txt)

            # Portfolio, positions, and risk formatters (empty and with open position)
            p0 = get_portfolio_summary(db_path, cfg.risk_policy)
            self.assertIn("PAPER PORTFOLIO", format_portfolio_text(p0))
            self.assertEqual(format_positions_text(p0), "No open paper positions.")
            self.assertIn("Open Positions: 0/", format_risk_text(p0, cfg.risk_policy))

            buy_res = execute_paper_buy(db_path, cfg.risk_policy, "RELIANCE", 2500.0, 2400.0, 2700.0)
            self.assertTrue(buy_res.success, buy_res.message)
            p1 = get_portfolio_summary(db_path, cfg.risk_policy)
            self.assertIn("Open Positions: 1", format_portfolio_text(p1))
            self.assertIn("RELIANCE:", format_positions_text(p1))
            self.assertIn("Active Holdings: RELIANCE", format_risk_text(p1, cfg.risk_policy))



    def test_fetch_google_news_rss_handles_none_query(self) -> None:
        class _DummyResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self) -> bytes:
                return b"<rss><channel></channel></rss>"

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            with patch("urllib.request.urlopen", return_value=_DummyResp()) as m_open:
                res = fetch_google_news_rss(db_path, None)
                self.assertEqual(res, [])
                req = m_open.call_args[0][0]
                self.assertIn("q=NSE%20India%20stocks", req.full_url)

if __name__ == "__main__":
    unittest.main()
