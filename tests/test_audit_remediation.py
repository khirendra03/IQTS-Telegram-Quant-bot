import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.engines.momentum import run_momentum_ranker
from iqts.engines.swing import run_swing_scan
from iqts.indicators.technical import date_aligned_relative_strength
from iqts.universe.security_master import list_instruments, seed_universe_from_config
from scripts.load_sample_data import generate_synthetic_bars


class TestAuditRemediation(unittest.TestCase):
    def test_synthetic_demo_excluded_from_production_scans(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            now_utc = datetime.now(timezone.utc).isoformat()
            with transaction(db_path) as conn:
                for inst in list_instruments(db_path, liquid_only=True):
                    bars = generate_synthetic_bars(
                        instrument_id=inst.instrument_id,
                        exchange=inst.exchange_primary,
                        start_price=1500.0,
                        daily_drift=0.002,
                        breakout_last_bar=True,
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
                                b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                                b.open, b.high, b.low, b.close, b.volume, b.currency,
                                b.adjustment_status, "synthetic_demo", "VALIDATED", 100, "demo", now_utc,
                            ),
                        )

            reg, cands = run_swing_scan(db_path, allow_demo=False, persist_signals=False)
            self.assertEqual(reg.regime, "INSUFFICIENT_DATA")
            self.assertEqual(cands, [])

            rep = run_momentum_ranker(db_path, allow_demo=False)
            self.assertEqual(rep.top_momentum, [])
            self.assertFalse(rep.benchmark_available)

    def test_date_aligned_rs_handles_missing_sessions(self):
        s_dates = ["2026-01-01", "2026-01-02", "2026-01-05"]
        s_closes = [100.0, 110.0, 120.0]
        b_dates = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-05"]
        b_closes = [200.0, 205.0, 207.0, 210.0]
        # Over matching dates [2026-01-01 .. 2026-01-05], lookback=2 -> 120/100 - 1 = 0.20, 210/200 - 1 = 0.05
        rs = date_aligned_relative_strength(s_dates, s_closes, b_dates, b_closes, lookback=2)
        self.assertIsNotNone(rs)
        self.assertAlmostEqual(rs, 0.15)


if __name__ == "__main__":
    unittest.main()
