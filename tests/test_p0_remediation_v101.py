"""Regression tests for v1.0.1 P0 forensic audit remediations and version consistency."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from iqts import __version__
from iqts.core.config import load_config
from iqts.data.reader import load_daily_series
from iqts.data.validator import OHLCVBar, validate_bars
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.execution.charges import calculate_charges, calculate_delivery_charges
from iqts.execution.paper_broker import execute_paper_buy
from iqts.portfolio.monitor import evaluate_open_paper_positions_eod
from iqts.risk.manager import evaluate_buy_risk
from iqts.security.auth import is_command_allowed
from iqts.universe.security_master import resolve_symbol_with_exchange, seed_universe_from_config


class TestP0RemediationV101(unittest.TestCase):
    def test_p0_1_exchange_aware_symbol_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            inst_bo, ex_bo = resolve_symbol_with_exchange(db_path, "RELIANCE.BO")
            inst_ns, ex_ns = resolve_symbol_with_exchange(db_path, "RELIANCE.NS")
            self.assertIsNotNone(inst_bo)
            self.assertIsNotNone(inst_ns)
            self.assertEqual(ex_bo, "BSE")
            self.assertEqual(ex_ns, "NSE")

    def test_p0_2_validator_allows_same_timestamp_across_nse_and_bse(self) -> None:
        ts = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
        bars = [
            OHLCVBar("INE002A01018", "NSE", "1d", ts, 2500, 2520, 2490, 2510, 100000, "UNADJUSTED", "nse_udiff", "x", "INR"),
            OHLCVBar("INE002A01018", "BSE", "1d", ts, 2501, 2521, 2491, 2511, 50000, "UNADJUSTED", "bse_bhavcopy", "y", "INR"),
        ]
        rep = validate_bars(bars)
        self.assertEqual(len(rep.valid_bars), 2)
        self.assertEqual(rep.rejected_count, 0)

    def test_p0_3_bse_paper_charges_match_exchange_rate(self) -> None:
        nse_c = calculate_delivery_charges("BUY", 1_000_000, exchange="NSE")
        bse_c = calculate_delivery_charges("BUY", 1_000_000, exchange="BSE")
        self.assertGreater(bse_c.exchange_txn_paise, nse_c.exchange_txn_paise)
        bt_bse = calculate_charges(date(2026, 12, 15), exchange="BSE", side="BUY", quantity=100, price_paise=10000)
        self.assertEqual(bse_c.exchange_txn_paise, bt_bse.exchange_txn_paise)

    def test_p0_4_private_chat_enforcement(self) -> None:
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        cfg_auth = type(cfg)(**{**cfg.__dict__, "allowed_user_ids": frozenset({12345})})
        ok_priv, st_priv = is_command_allowed("/portfolio", 12345, cfg_auth, chat_type="private")
        ok_grp, st_grp = is_command_allowed("/portfolio", 12345, cfg_auth, chat_type="group")
        self.assertTrue(ok_priv)
        self.assertEqual(st_priv, "ALLOWED")
        self.assertFalse(ok_grp)
        self.assertEqual(st_grp, "PRIVATE_CHAT_ONLY")

    def test_p0_5_6_7_eod_monitor_cost_aware_risk_and_unadjusted_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            inst, _ = resolve_symbol_with_exchange(db_path, "RELIANCE")
            assert inst is not None

            # Insert UNADJUSTED official bars (P0 #7)
            now_utc = datetime.now(timezone.utc).isoformat()
            with transaction(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency,
                        adjustment_status, provider, data_quality_status,
                        data_quality_score, source_reference, retrieved_at_utc
                    ) VALUES (?, 'NSE', '1d', '2026-12-15T10:00:00+00:00', 2500, 2520, 2380, 2400, 100000, 'INR', 'UNADJUSTED', 'nse_udiff', 'OFFICIAL_EXCHANGE', 100, 'udiff', ?);
                    """,
                    (inst.instrument_id, now_utc),
                )

            s = load_daily_series(db_path, inst.instrument_id, allow_demo=False)
            self.assertIsNotNone(s)
            assert s is not None
            self.assertEqual(s.closes[-1], 2400.0)

            # Cost-aware risk sizing (P0 #6): with ₹150 cap and ₹15.93 DP + slippage buffer, qty == 1 (vs 2 nominal)
            rp_cost = {**cfg.risk_policy, "capital_policy": {**cfg.risk_policy.get("capital_policy", {}), "include_costs_in_sizing": True}}
            dec = evaluate_buy_risk(db_path, rp_cost, "RELIANCE", 2500.0, 2425.0, 20000.0, 20000.0)
            self.assertTrue(dec.approved)
            self.assertEqual(dec.quantity, 1)
            self.assertGreater(dec.estimated_cost_inr, 15.0)
            self.assertLessEqual(dec.total_effective_risk_inr, 150.0)

            # EOD monitor triggers STOP_LOSS when low=2380 <= SL=2425 (P0 #5)
            buy_res = execute_paper_buy(db_path, cfg.risk_policy, "RELIANCE", 2500.0, 2425.0, 2700.0)
            self.assertTrue(buy_res.success, buy_res.message)
            exits = evaluate_open_paper_positions_eod(db_path, cfg.risk_policy, allow_demo=False)
            self.assertEqual(len(exits), 1)
            self.assertTrue(exits[0].success)

    def test_version_consistency(self) -> None:
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        self.assertEqual(__version__, "1.0.1")
        self.assertEqual(cfg.version, "1.0.1")
        pyproj = Path("pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "1.0.1"', pyproj)


if __name__ == "__main__":
    unittest.main()
