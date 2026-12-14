import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.migrations import run_migrations
from iqts.execution.charges import calculate_delivery_charges
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.portfolio.ledger import get_portfolio_summary, get_recent_journal
from iqts.risk.manager import evaluate_buy_risk
from iqts.universe.security_master import seed_universe_from_config


class TestRiskAndPaper(unittest.TestCase):
    def test_statutory_charges_and_sizing(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        buy_chg = calculate_delivery_charges("BUY", 750000, cfg.risk_policy.get("statutory_costs"))
        sell_chg = calculate_delivery_charges("SELL", 750000, cfg.risk_policy.get("statutory_costs"))
        self.assertGreater(sell_chg.dp_charge_paise, 0)
        self.assertEqual(buy_chg.dp_charge_paise, 0)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            # Capital 20,000, Entry 500, Stop 490 -> risk/share = 10 -> Q_risk = 150/10 = 15 shares (INR 7,500)
            dec = evaluate_buy_risk(db_path, cfg.risk_policy, "RELIANCE", 500.0, 490.0, 20000.0, 20000.0)
            self.assertTrue(dec.approved)
            self.assertEqual(dec.quantity, 15)

    def test_paper_buy_partial_sell_and_reconciliation(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            buy_res = execute_paper_buy(db_path, cfg.risk_policy, "RELIANCE", 500.0, 490.0, 530.0, slippage_bps=0.0)
            self.assertTrue(buy_res.success, buy_res.message)
            self.assertEqual(buy_res.quantity, 15)

            # Duplicate position must be blocked
            dup_res = execute_paper_buy(db_path, cfg.risk_policy, "RELIANCE", 505.0, 495.0, 535.0, slippage_bps=0.0)
            self.assertFalse(dup_res.success)
            self.assertIn("DUPLICATE_OPEN_POSITION", dup_res.message)

            # Micro partial sell below INR 2,500 must be blocked
            micro_sell = execute_paper_sell(db_path, cfg.risk_policy, "RELIANCE", 520.0, quantity=2, slippage_bps=0.0)
            self.assertFalse(micro_sell.success)

            # Valid partial sell of 6 shares @ 520 (INR 3,120 >= 2,500)
            part_sell = execute_paper_sell(db_path, cfg.risk_policy, "RELIANCE", 520.0, quantity=6, slippage_bps=0.0)
            self.assertTrue(part_sell.success, part_sell.message)

            summary = get_portfolio_summary(db_path, cfg.risk_policy)
            self.assertEqual(len(summary.positions), 1)
            self.assertEqual(summary.positions[0].quantity, 9)
            self.assertEqual(summary.positions[0].entry_price, 500.0)  # Entry basis preserved

            # Close remaining 9 shares
            close_sell = execute_paper_sell(db_path, cfg.risk_policy, "RELIANCE", 530.0, slippage_bps=0.0)
            self.assertTrue(close_sell.success, close_sell.message)

            final_summary = get_portfolio_summary(db_path, cfg.risk_policy)
            self.assertEqual(len(final_summary.positions), 0)
            self.assertGreater(final_summary.realized_pnl, 0.0)
            self.assertEqual(len(get_recent_journal(db_path)), 2)


if __name__ == "__main__":
    unittest.main()
