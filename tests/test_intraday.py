import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.calendar import IST
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.engines.intraday import run_intraday_scan
from iqts.indicators.intraday import opening_range, session_vwap
from iqts.universe.security_master import seed_universe_from_config


class TestIntraday(unittest.TestCase):
    def _insert_intraday_session(self, db_path: Path, last_hour: int = 10) -> None:
        start_ist = datetime(2026, 12, 14, 9, 15, tzinfo=IST)
        now_utc = datetime.now(timezone.utc).isoformat()
        with transaction(db_path) as conn:
            price = 1400.0
            for i in range(30):
                dt_ist = start_ist + timedelta(minutes=5 * i)
                if i == 29 and last_hour >= 15:
                    dt_ist = datetime(2026, 12, 14, 15, 5, tzinfo=IST)
                is_brk = i == 29
                o = price
                c = price + (12.0 if is_brk else 0.5)
                h = max(o, c) + 1.0
                l = min(o, c) - 1.0
                v = 50000.0 if is_brk else 10000.0
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency,
                        adjustment_status, provider, data_quality_status,
                        data_quality_score, source_reference, retrieved_at_utc
                    ) VALUES (?, 'NSE', '5m', ?, ?, ?, ?, ?, ?, 'INR', 'UNADJUSTED', 'intraday_test', 'VALIDATED', 100, 'test', ?);
                    """,
                    ("INE002A01018", dt_ist.astimezone(timezone.utc).isoformat(), o, h, l, c, v, now_utc),
                )
                price = c

    def test_vwap_or_and_orb_signal(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            self._insert_intraday_session(db_path, last_hour=11)

            cands = run_intraday_scan(db_path, timeframe="5m")
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0].eligibility, "RESEARCH_ONLY")
            self.assertEqual(cands[0].status, "RESEARCH_SIGNAL")
            self.assertEqual(cands[0].setup_type, "ORB_LONG")

    def test_near_close_cutoff_rejects_entry(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            self._insert_intraday_session(db_path, last_hour=15)

            cands = run_intraday_scan(db_path, timeframe="5m")
            self.assertEqual(len(cands), 1)
            self.assertEqual(cands[0].status, "REJECTED")
            self.assertIn("NO_NEW_ENTRIES_NEAR_CLOSE", cands[0].rejection_reason)

    def test_intraday_indicators(self):
        ts = [
            datetime(2026, 12, 14, 9, 15, tzinfo=IST).astimezone(timezone.utc).isoformat(),
            datetime(2026, 12, 14, 9, 20, tzinfo=IST).astimezone(timezone.utc).isoformat(),
            datetime(2026, 12, 14, 9, 30, tzinfo=IST).astimezone(timezone.utc).isoformat(),
        ]
        or_bounds = opening_range(ts, [102.0, 105.0, 110.0], [99.0, 101.0, 106.0], range_minutes=15)
        self.assertEqual(or_bounds, (105.0, 99.0))
        vwap = session_vwap(ts, [102.0, 105.0, 110.0], [99.0, 101.0, 106.0], [100.0, 104.0, 109.0], [100.0, 100.0, 100.0])
        self.assertIsNotNone(vwap)


if __name__ == "__main__":
    unittest.main()
