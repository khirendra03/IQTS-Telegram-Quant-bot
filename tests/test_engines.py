import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.connection import get_connection, transaction
from iqts.database.migrations import run_migrations
from iqts.engines.momentum import run_momentum_ranker
from iqts.engines.regime import assess_market_regime
from iqts.engines.swing import run_swing_scan
from iqts.universe.security_master import list_instruments, seed_universe_from_config
from scripts.load_sample_data import generate_synthetic_bars


class TestEngines(unittest.TestCase):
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
                            b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                            b.open, b.high, b.low, b.close, b.volume, b.currency,
                            b.adjustment_status, b.provider, "VALIDATED", 100, b.source_reference, now_utc,
                        ),
                    )

    def test_regime_swing_and_momentum(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            self._populate_db(db_path, cfg)

            regime = assess_market_regime(db_path, allow_demo=True)
            self.assertEqual(regime.regime, "BULLISH")

            swing_cfg = cfg.strategies.get("engines", {}).get("swing_breakout_v1", {})
            ref_dt = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)
            reg, cands = run_swing_scan(db_path, strategy_cfg=swing_cfg, persist_signals=True, allow_demo=True, reference_dt=ref_dt)
            self.assertEqual(reg.regime, "BULLISH")
            validated = [c for c in cands if c.status == "VALIDATED"]
            self.assertGreaterEqual(len(validated), 1)
            for c in validated:
                self.assertLess(c.stop_loss, c.entry)
                self.assertGreater(c.target, c.entry)

            conn = get_connection(db_path)
            sig_count = conn.execute("SELECT COUNT(*) FROM signals;").fetchone()[0]
            evt_count = conn.execute("SELECT COUNT(*) FROM signal_events;").fetchone()[0]
            conn.close()
            self.assertEqual(sig_count, len(cands))
            self.assertEqual(evt_count, len(cands))

            rep = run_momentum_ranker(db_path, allow_demo=True)
            self.assertGreaterEqual(len(rep.top_momentum), 1)
            self.assertGreaterEqual(len(rep.sector_strength), 1)


if __name__ == "__main__":
    unittest.main()
