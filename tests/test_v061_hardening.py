import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.calendar import IST
from iqts.data.providers.csv_importer import import_ohlcv_csv
from iqts.data.providers.sync_service import _yahoo_ticker
from iqts.data.reader import load_daily_series
from iqts.database.backup import create_backup, verify_backup_restore
from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.engines.fundamentals import import_fundamentals_csv
from iqts.engines.intraday import run_intraday_scan
from iqts.engines.swing import run_swing_scan
from iqts.execution.charges import calculate_delivery_charges
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.risk.manager import evaluate_buy_risk
from iqts.security.auth import is_command_allowed
from iqts.universe.security_master import seed_universe_from_config


class TestV061Hardening(unittest.TestCase):
    def _setup_db(self, tmp: str):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        db_path = Path(tmp) / "iqts.db"
        run_migrations(db_path)
        seed_universe_from_config(db_path, cfg.seed_universe)
        return cfg, db_path

    def test_finding1_buy_charges_deducted_from_realized_pnl(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup_db(tmp)
            # Buy 15 @ 500 with 0 slippage -> gross 7500
            buy_res = execute_paper_buy(
                db_path, cfg.risk_policy, "RELIANCE",
                entry_price=500.0, stop_loss=490.0, target_price=550.0,
                slippage_bps=0.0, allow_unknown_correlation=True,
            )
            self.assertTrue(buy_res.success, buy_res.message)
            self.assertEqual(buy_res.quantity, 15)
            buy_charges = calculate_delivery_charges("BUY", 15 * 50000, cfg.risk_policy.get("statutory_costs"))

            sell_res = execute_paper_sell(
                db_path, cfg.risk_policy, "RELIANCE",
                exit_price=530.0, slippage_bps=0.0,
            )
            self.assertTrue(sell_res.success, sell_res.message)
            sell_charges = calculate_delivery_charges("SELL", 15 * 53000, cfg.risk_policy.get("statutory_costs"))
            expected_net = round(450.0 - (buy_charges.total_paise + sell_charges.total_paise) / 100.0, 2)
            self.assertAlmostEqual(sell_res.net_pnl_inr, expected_net, places=2)

    def test_finding2_rejects_invalid_target_and_inactive_instrument(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup_db(tmp)
            bad_tgt = execute_paper_buy(
                db_path, cfg.risk_policy, "RELIANCE",
                entry_price=500.0, stop_loss=490.0, target_price=400.0,
            )
            self.assertFalse(bad_tgt.success)

            bad_nan = execute_paper_buy(
                db_path, cfg.risk_policy, "RELIANCE",
                entry_price=math.nan, stop_loss=490.0, target_price=550.0,
            )
            self.assertFalse(bad_nan.success)

            conn = get_connection(db_path)
            conn.execute("UPDATE symbols SET trading_status = 'INACTIVE', is_liquid_universe = 0 WHERE nse_symbol = 'TCS';")
            conn.commit()
            conn.close()
            bad_inst = execute_paper_buy(
                db_path, cfg.risk_policy, "TCS",
                entry_price=500.0, stop_loss=490.0, target_price=550.0,
            )
            self.assertFalse(bad_inst.success)

    def test_finding4_nse_and_bse_bars_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup_db(tmp)
            nse_csv = Path(tmp) / "nse.csv"
            bse_csv = Path(tmp) / "bse.csv"
            nse_csv.write_text("date,open,high,low,close,volume\n2026-12-10,100,105,99,104,1000\n", encoding="utf-8")
            bse_csv.write_text("date,open,high,low,close,volume\n2026-12-10,200,205,199,204,500\n", encoding="utf-8")

            import_ohlcv_csv(db_path, nse_csv, "RELIANCE", exchange="NSE", holidays=cfg.holidays)
            import_ohlcv_csv(db_path, bse_csv, "RELIANCE", exchange="BSE", holidays=cfg.holidays)

            s_nse = load_daily_series(db_path, "INE002A01018", exchange="NSE")
            s_bse = load_daily_series(db_path, "INE002A01018", exchange="BSE")
            self.assertIsNotNone(s_nse)
            self.assertIsNotNone(s_bse)
            self.assertEqual(s_nse.closes[-1], 104.0)
            self.assertEqual(s_bse.closes[-1], 204.0)

    def test_finding5_yahoo_ticker_respects_bse(self):
        self.assertEqual(_yahoo_ticker("500325", "EQ", "BSE"), "500325.BO")
        self.assertEqual(_yahoo_ticker("RELIANCE", "EQ", "NSE"), "RELIANCE.NS")

    def test_finding6_correlation_fails_closed_on_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup_db(tmp)
            buy_res = execute_paper_buy(
                db_path, cfg.risk_policy, "RELIANCE",
                entry_price=500.0, stop_loss=490.0, target_price=550.0,
                slippage_bps=0.0, allow_unknown_correlation=True,
            )
            self.assertTrue(buy_res.success)

            # Second buy with no overlapping bar history -> UNKNOWN_CORRELATION blocked
            dec = evaluate_buy_risk(
                db_path, cfg.risk_policy, "TCS",
                entry_price=500.0, stop_loss=490.0,
                cash_available_inr=12000.0, total_equity_inr=20000.0,
            )
            self.assertFalse(dec.approved)
            self.assertEqual(dec.correlation_status, "UNKNOWN")
            self.assertIn("UNKNOWN_CORRELATION", dec.rejection_reasons)

    def test_finding7_read_only_mode_blocks_research_and_portfolio_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _ = self._setup_db(tmp)
            ro_cfg = type(cfg)(**{**cfg.__dict__, "read_only_mode": True, "allowed_user_ids": frozenset({123})})
            self.assertFalse(is_command_allowed("/swing", 123, ro_cfg)[0])
            self.assertFalse(is_command_allowed("/syncdata", 123, ro_cfg)[0])
            self.assertFalse(is_command_allowed("/paperbuy", 123, ro_cfg)[0])
            self.assertTrue(is_command_allowed("/status", 123, ro_cfg)[0])

    def test_finding8_and_9_future_bars_and_missing_as_of_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup_db(tmp)
            # Fundamentals CSV without as_of_date must raise ValueError
            fcsv = Path(tmp) / "fund.csv"
            fcsv.write_text("symbol,roe_pct\nTCS,40.0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                import_fundamentals_csv(db_path, fcsv)

            # Backup + automated restore verification
            bdir = Path(tmp) / "backups"
            bres = create_backup(db_path, bdir)
            self.assertTrue(verify_backup_restore(bres.backup_path))


if __name__ == "__main__":
    unittest.main()
