import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.providers.google_finance_csv import import_google_finance_csv_text
from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import seed_universe_from_config


class TestGoogleFinanceSync(unittest.TestCase):
    def test_google_finance_csv_import(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            sample_csv = (
                "Symbol,Date,Open,High,Low,Close,Volume\n"
                "NSE:RELIANCE,12/10/2026 15:30:00,1410,1430,1405,1425,250000\n"
                "NSE:TCS,12/11/2026 15:30:00,3800,3850,3790,3840,180000\n"
            )
            saved, rejected = import_google_finance_csv_text(db_path, sample_csv, holidays=cfg.holidays)
            self.assertEqual(saved, 2)
            self.assertEqual(rejected, 0)

            conn = get_connection(db_path)
            prov = conn.execute("SELECT DISTINCT provider FROM market_bars;").fetchall()
            conn.close()
            self.assertEqual([r[0] for r in prov], ["google_finance_sheet"])


if __name__ == "__main__":
    unittest.main()
