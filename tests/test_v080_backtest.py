import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from iqts.backtest.engine import run_portfolio_backtest
from iqts.backtest.fills import simulate_exit_on_bar, simulate_next_open_entry
from iqts.backtest.walk_forward import check_no_lookahead, run_walk_forward
from iqts.core.config import load_config
from iqts.data.calendar import IST
from iqts.data.reader import BarSeries
from iqts.database.migrations import run_migrations
from iqts.execution.charges import calculate_charges
from iqts.universe.security_master import seed_universe_from_config


def _make_trending_series(
    symbol: str,
    instrument_id: str,
    days: int = 280,
    start_price: float = 400.0,
    daily_step: float = 1.2,
    bench: bool = False,
) -> BarSeries:
    base_dt = datetime(2025, 1, 1, 15, 30, tzinfo=IST)
    ts_list, opens, highs, lows, closes, vols = [], [], [], [], [], []
    p = start_price
    cur_dt = base_dt
    count = 0
    while count < days:
        if cur_dt.weekday() < 5:
            if not bench and count >= 210 and count % 15 == 0:
                p += daily_step * 4.0  # Breakout impulse
                vol = 300000.0
            else:
                p += daily_step
                vol = 100000.0
            ts_list.append(cur_dt.astimezone(cur_dt.tzinfo).isoformat())
            opens.append(round(p - 0.5, 2))
            highs.append(round(p + 3.0, 2))
            lows.append(round(p - 2.0, 2))
            closes.append(round(p, 2))
            vols.append(vol)
            count += 1
        cur_dt += timedelta(days=1)

    return BarSeries(
        instrument_id=instrument_id,
        symbol=symbol,
        exchange="NSE",
        sector="Energy",
        timestamps_utc=ts_list,
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=vols,
        min_quality_score=100,
        provider="test_series",
    )


class TestV080Backtest(unittest.TestCase):
    def test_date_aware_historical_charges_schedules(self):
        # Pre-Oct 2024 vs Oct 2024-Mar 2026 vs FY 2026-27
        c_old = calculate_charges(date(2024, 8, 15), "NSE", "EQ", "DELIVERY", "SELL", 100, 50000)
        c_mid = calculate_charges(date(2025, 6, 15), "NSE", "EQ", "DELIVERY", "SELL", 100, 50000)
        c_new = calculate_charges(date(2026, 12, 15), "NSE", "EQ", "DELIVERY", "SELL", 100, 50000)
        self.assertGreater(c_old.exchange_txn_paise, c_mid.exchange_txn_paise)
        self.assertGreater(c_new.exchange_txn_paise, c_mid.exchange_txn_paise)
        self.assertEqual(c_new.dp_charge_paise, 1593)

        # Custom DP=0 profile
        c_nodp = calculate_charges(date(2026, 12, 15), "NSE", "EQ", "DELIVERY", "SELL", 100, 50000, dp_charge_paise=0)
        self.assertEqual(c_nodp.dp_charge_paise, 0)

    def test_conservative_fill_model_gaps_and_ambiguous_bar(self):
        # Entry gap > 3% rejected
        gap_rej = simulate_next_open_entry(bar_open=525.0, bar_volume=10000, prev_close=500.0, planned_entry=500.0)
        self.assertFalse(gap_rej.filled)

        # Gap down through stop -> exits at bar_open (worse than stop)
        gap_sl = simulate_exit_on_bar(
            bar_open=470.0, bar_high=480.0, bar_low=465.0, bar_volume=10000,
            stop_loss_paise=48500, target_paise=55000, slippage_bps=0.0,
        )
        self.assertIsNotNone(gap_sl)
        self.assertEqual(gap_sl.fill_price_paise, 47000)
        self.assertEqual(gap_sl.reason, "GAP_STOP_LOSS")

        # Ambiguous bar (both stop and target hit) -> conservatively assumes STOP_LOSS
        amb = simulate_exit_on_bar(
            bar_open=500.0, bar_high=560.0, bar_low=480.0, bar_volume=10000,
            stop_loss_paise=48500, target_paise=55000, slippage_bps=0.0,
        )
        self.assertIsNotNone(amb)
        self.assertTrue(amb.ambiguous)
        self.assertEqual(amb.reason, "AMBIGUOUS_BAR_CONSERVATIVE_STOP")

    def test_backtest_determinism_walk_forward_and_no_lookahead(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            bench = _make_trending_series("NIFTY50", "NIFTY50", days=280, start_price=20000.0, daily_step=10.0, bench=True)
            stock = _make_trending_series("RELIANCE", "INE002A01018", days=280, start_price=400.0, daily_step=1.2, bench=False)
            smap = {"RELIANCE": stock}

            res1 = run_portfolio_backtest(
                db_path, strategy_cfg=cfg.strategies.get("swing"), risk_policy=cfg.risk_policy,
                series_override=smap, bench_override=bench,
            )
            res2 = run_portfolio_backtest(
                db_path, strategy_cfg=cfg.strategies.get("swing"), risk_policy=cfg.risk_policy,
                series_override=smap, bench_override=bench,
            )
            self.assertEqual(res1.metrics, res2.metrics)
            self.assertEqual(res1.equity_curve_inr, res2.equity_curve_inr)
            self.assertGreater(res1.signals_generated, 0)

            cutoff = res1.equity_curve_dates[230]
            self.assertTrue(
                check_no_lookahead(
                    db_path, smap, bench, cutoff_date=cutoff,
                    strategy_cfg=cfg.strategies.get("swing"), risk_policy=cfg.risk_policy,
                )
            )

            wf = run_walk_forward(
                db_path, strategy_cfg=cfg.strategies.get("swing"), risk_policy=cfg.risk_policy,
                train_bars=180, test_bars=40, series_override=smap, bench_override=bench,
            )
            self.assertGreaterEqual(len(wf), 2)


if __name__ == "__main__":
    unittest.main()
