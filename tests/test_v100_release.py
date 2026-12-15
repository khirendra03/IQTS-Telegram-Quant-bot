"""Unit tests for v1.0.0 release: Watchlist, Price Alerts, Equity Snapshots, CSV Export, HTML Formatting."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.connection import get_connection, transaction
from iqts.database.migrations import run_migrations
from iqts.engines.alerts import (
    add_watch,
    cancel_price_alert,
    create_price_alert,
    evaluate_active_alerts,
    list_price_alerts,
    list_watchlist,
    remove_watch,
)
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.portfolio.snapshots import export_journal_csv_bytes, record_equity_snapshot
from iqts.telegram.formatters import format_alerts_text, format_watchlist_text
from iqts.universe.security_master import list_instruments, seed_universe_from_config
from scripts.load_sample_data import generate_synthetic_bars


class TestV100Release(unittest.TestCase):
    def test_watchlist_alerts_snapshots_and_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            now_utc = datetime.now(timezone.utc).isoformat()

            with transaction(db_path) as conn:
                for inst in list_instruments(db_path, liquid_only=True):
                    bars = generate_synthetic_bars(
                        instrument_id=inst.instrument_id,
                        exchange=inst.exchange_primary,
                        start_price=2500.0,
                        daily_drift=0.002,
                        breakout_last_bar=False,
                        holidays=cfg.holidays,
                        trading_days=60,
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

            # Watchlist CRUD + HTML formatting with special char escaping
            ok, _ = add_watch(db_path, "RELIANCE", "Q3 breakout & volume watch")
            self.assertTrue(ok)
            wl = list_watchlist(db_path, allow_demo=True)
            self.assertEqual(len(wl), 1)
            self.assertIsNotNone(wl[0].last_close)
            wl_html = format_watchlist_text(wl)
            self.assertIn("<b>RELIANCE</b>", wl_html)
            self.assertIn("Q3 breakout &amp; volume watch", wl_html)
            ok_rm, _ = remove_watch(db_path, "RELIANCE")
            self.assertTrue(ok_rm)

            # Price Alerts CRUD & trigger evaluation
            ok_a1, _ = create_price_alert(db_path, "RELIANCE", "ABOVE", 100.0)
            ok_a2, _ = create_price_alert(db_path, "RELIANCE", "ABOVE", 999999.0)
            self.assertTrue(ok_a1 and ok_a2)
            active = list_price_alerts(db_path, active_only=True)
            self.assertEqual(len(active), 2)
            self.assertIn("<b>RELIANCE</b>", format_alerts_text(active))

            triggered = evaluate_active_alerts(db_path, allow_demo=True)
            self.assertEqual(len(triggered), 1)
            self.assertEqual(triggered[0].target_price, 100.0)

            remaining = list_price_alerts(db_path, active_only=True)
            self.assertEqual(len(remaining), 1)
            ok_c, _ = cancel_price_alert(db_path, remaining[0].alert_id)
            self.assertTrue(ok_c)
            self.assertEqual(list_price_alerts(db_path, active_only=True), [])

            # Paper trade -> Equity Snapshot -> CSV Export
            buy_res = execute_paper_buy(db_path, cfg.risk_policy, "RELIANCE", 2500.0, 2400.0, 2700.0)
            self.assertTrue(buy_res.success, buy_res.message)
            sell_res = execute_paper_sell(db_path, cfg.risk_policy, "RELIANCE", 2650.0)
            self.assertTrue(sell_res.success, sell_res.message)

            record_equity_snapshot(db_path, cfg.risk_policy)
            conn = get_connection(db_path)
            snap_cnt = int(conn.execute("SELECT COUNT(*) FROM portfolio_snapshots;").fetchone()[0])
            conn.close()
            self.assertEqual(snap_cnt, 1)

            csv_bytes = export_journal_csv_bytes(db_path)
            csv_txt = csv_bytes.decode("utf-8")
            self.assertIn("trade_id,symbol,exchange", csv_txt)
            self.assertIn("RELIANCE", csv_txt)


if __name__ == "__main__":
    unittest.main()
