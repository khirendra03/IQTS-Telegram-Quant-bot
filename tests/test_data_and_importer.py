import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.providers.csv_importer import import_ohlcv_csv
from iqts.data.validator import OHLCVBar, validate_bars
from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import seed_universe_from_config


class TestDataAndImporter(unittest.TestCase):
    def test_validator_rejects_bad_bars(self):
        good = OHLCVBar(
            instrument_id="INE002A01018",
            exchange="NSE",
            timeframe="1d",
            market_timestamp_utc=datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc),
            open=1400.0,
            high=1420.0,
            low=1390.0,
            close=1415.0,
            volume=100000.0,
            adjustment_status="ADJUSTED",
            provider="test",
        )
        bad_high_low = OHLCVBar(
            instrument_id="INE002A01018",
            exchange="NSE",
            timeframe="1d",
            market_timestamp_utc=datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc),
            open=1400.0,
            high=1380.0,
            low=1390.0,
            close=1385.0,
            volume=100000.0,
            adjustment_status="ADJUSTED",
            provider="test",
        )
        weekend = OHLCVBar(
            instrument_id="INE002A01018",
            exchange="NSE",
            timeframe="1d",
            market_timestamp_utc=datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc),  # Saturday
            open=1400.0,
            high=1420.0,
            low=1390.0,
            close=1415.0,
            volume=100000.0,
            adjustment_status="ADJUSTED",
            provider="test",
        )
        report = validate_bars([good, good, bad_high_low, weekend])
        self.assertEqual(len(report.valid_bars), 1)
        self.assertEqual(report.rejected_count, 3)

    def test_csv_importer_end_to_end(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            csv_file = Path(tmp) / "reliance_1d.csv"
            csv_file.write_text(
                "date,open,high,low,close,volume\n"
                "2026-12-10,1410,1430,1405,1425,250000\n"
                "2026-12-11,1426,1455,1420,1450,310000\n"
                "2026-12-12,1450,1460,1440,1455,10000\n",  # Saturday -> rejected
                encoding="utf-8",
            )
            summary = import_ohlcv_csv(
                db_path=db_path,
                csv_path=csv_file,
                symbol_or_isin="RELIANCE.NS",
                holidays=cfg.holidays,
            )
            self.assertEqual(summary.inserted_or_updated, 2)
            self.assertEqual(summary.rejected, 1)

            conn = get_connection(db_path)
            count = conn.execute("SELECT COUNT(*) FROM market_bars;").fetchone()[0]
            conn.close()
            self.assertEqual(count, 2)


if __name__ == "__main__":
    unittest.main()
