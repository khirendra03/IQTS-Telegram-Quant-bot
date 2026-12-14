import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import (
    import_universe_csv,
    list_instruments,
    resolve_symbol,
    seed_universe_from_config,
)


class TestSecurityMaster(unittest.TestCase):
    def test_seed_resolve_and_csv_import(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seeded = seed_universe_from_config(db_path, cfg.seed_universe)
            self.assertGreaterEqual(seeded, 5)

            rel_ns = resolve_symbol(db_path, "RELIANCE.NS")
            rel_bse = resolve_symbol(db_path, "500325.BO")
            self.assertIsNotNone(rel_ns)
            self.assertIsNotNone(rel_bse)
            self.assertEqual(rel_ns.instrument_id, rel_bse.instrument_id)

            csv_path = Path(tmp) / "extra.csv"
            csv_path.write_text(
                "isin,company_name,nse_symbol,bse_code,sector,is_liquid_universe\n"
                "INE062A01020,State Bank of India,SBIN,500112,Financial Services,true\n",
                encoding="utf-8",
            )
            added = import_universe_csv(db_path, csv_path)
            self.assertEqual(added, 1)
            sbin = resolve_symbol(db_path, "SBIN")
            self.assertIsNotNone(sbin)
            self.assertEqual(sbin.isin, "INE062A01020")
            self.assertGreaterEqual(len(list_instruments(db_path, liquid_only=True)), 6)


if __name__ == "__main__":
    unittest.main()
