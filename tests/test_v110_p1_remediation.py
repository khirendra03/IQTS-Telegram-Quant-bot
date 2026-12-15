import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from iqts.core.config import load_config
from iqts.core.runtime import detect_runtime_env, resolve_runtime_paths
from iqts.core.scheduler import acquire_job_lock
from iqts.database.connection import get_connection, transaction
from iqts.database.migrations import run_migrations
from iqts.engines.news import normalize_rss_pubdate, parse_rss_xml
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.portfolio.monitor import evaluate_open_paper_positions_eod
from iqts.risk.manager import evaluate_buy_risk
from iqts.universe.security_master import (
    Instrument,
    get_universe_as_of,
    record_universe_membership,
    resolve_symbol_with_exchange,
    upsert_instrument,
)


class TestV110P1Remediation(unittest.TestCase):
    def test_p1e_strict_exchange_resolution_and_sell_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)

            upsert_instrument(
                db_path,
                Instrument(
                    instrument_id="INE001A01036",
                    isin="INE001A01036",
                    company_name="NSE Only Co",
                    nse_symbol="NSEONLY",
                    bse_code=None,
                    exchange_primary="NSE",
                ),
            )
            inst_nse, ex_nse = resolve_symbol_with_exchange(db_path, "NSE:NSEONLY")
            self.assertIsNotNone(inst_nse)
            self.assertEqual(ex_nse, "NSE")

            inst_bse, ex_bse = resolve_symbol_with_exchange(db_path, "BSE:NSEONLY")
            self.assertIsNone(inst_bse)
            self.assertEqual(ex_bse, "BSE")

            # Dual-listed instrument: buy on NSE, sell on BSE must fail, sell on NSE must succeed
            upsert_instrument(
                db_path,
                Instrument(
                    instrument_id="INE002A01018",
                    isin="INE002A01018",
                    company_name="Reliance Industries Ltd",
                    nse_symbol="RELIANCE",
                    bse_code="500325",
                    exchange_primary="NSE",
                ),
            )
            buy_res = execute_paper_buy(
                db_path, cfg.risk_policy, "NSE:RELIANCE", 100.0, 90.0, 130.0, slippage_bps=0.0
            )
            self.assertTrue(buy_res.success, buy_res.message)

            sell_bse = execute_paper_sell(db_path, cfg.risk_policy, "BSE:RELIANCE", 110.0, slippage_bps=0.0)
            self.assertFalse(sell_bse.success)

            sell_nse = execute_paper_sell(db_path, cfg.risk_policy, "NSE:RELIANCE", 110.0, slippage_bps=0.0)
            self.assertTrue(sell_nse.success, sell_nse.message)

    def test_p1e_monitor_date_guard_and_gap_fill_plus_stressed_risk(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)

            dec = evaluate_buy_risk(
                db_path, cfg.risk_policy, "RELIANCE", 100.0, 90.0, 20000.0, 20000.0
            )
            self.assertTrue(dec.approved)
            self.assertGreater(dec.stressed_gap_risk_inr, dec.total_effective_risk_inr)

            upsert_instrument(
                db_path,
                Instrument(
                    instrument_id="INE002A01018",
                    isin="INE002A01018",
                    company_name="Reliance Industries Ltd",
                    nse_symbol="RELIANCE",
                    bse_code="500325",
                    exchange_primary="NSE",
                ),
            )
            buy_res = execute_paper_buy(
                db_path, cfg.risk_policy, "NSE:RELIANCE", 100.0, 95.0, 120.0, slippage_bps=0.0
            )
            self.assertTrue(buy_res.success)

            # Force opened_at_utc to 2026-12-10 and insert an older bar (2026-12-09) that hits SL
            with transaction(db_path) as conn:
                conn.execute("UPDATE positions SET opened_at_utc = '2026-12-10T04:00:00+00:00';")
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency, adjustment_status,
                        provider, data_quality_status, data_quality_score, retrieved_at_utc
                    ) VALUES (?, 'NSE', '1d', '2026-12-09T10:00:00+00:00', 96.0, 98.0, 90.0, 92.0, 1000, 'INR', 'UNADJUSTED', 'nse_cm_udiff', 'OFFICIAL_EXCHANGE', 100, '2026-12-09T11:00:00+00:00');
                    """,
                    ("INE002A01018",),
                )
            # Older bar must NOT trigger exit
            res_old = evaluate_open_paper_positions_eod(db_path, cfg.risk_policy, allow_demo=False)
            self.assertEqual(res_old, [])

            # Insert gap-down bar on 2026-12-11 (open=88.0 <= SL=95.0) -> must fill at 88.0
            with transaction(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency, adjustment_status,
                        provider, data_quality_status, data_quality_score, retrieved_at_utc
                    ) VALUES (?, 'NSE', '1d', '2026-12-11T10:00:00+00:00', 88.0, 92.0, 87.0, 91.0, 1000, 'INR', 'UNADJUSTED', 'nse_cm_udiff', 'OFFICIAL_EXCHANGE', 100, '2026-12-11T11:00:00+00:00');
                    """,
                    ("INE002A01018",),
                )
            res_gap = evaluate_open_paper_positions_eod(db_path, cfg.risk_policy, allow_demo=False)
            self.assertEqual(len(res_gap), 1)
            self.assertTrue(res_gap[0].success)
            self.assertAlmostEqual(res_gap[0].fill_price_inr, 87.96, places=2)  # 88.0 with 5 bps slippage

    def test_p1a_runtime_detection_and_colab_notebook(self):
        with patch.dict(os.environ, {"IQTS_ENV": "COLAB"}):
            self.assertEqual(detect_runtime_env(), "COLAB")
        with tempfile.TemporaryDirectory() as tmp:
            drive_root = Path(tmp)
            paths = resolve_runtime_paths("COLAB", drive_root=drive_root)
            self.assertTrue(paths.drive_persisted)
            self.assertEqual(paths.db_path, drive_root / "IQTS" / "iqts.db")

        nb_path = Path("notebooks/IQTS_Colab_Launcher.ipynb")
        self.assertTrue(nb_path.exists())
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(nb.get("cells", [])), 4)

    def test_p1b_scheduler_stale_lock_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)

            self.assertTrue(acquire_job_lock(db_path, "eod_digest", "2026-12-15"))
            # Fresh lock (< 30 min) must block duplicate acquisition
            self.assertFalse(acquire_job_lock(db_path, "eod_digest", "2026-12-15"))

            # Backdate started_at_utc by 45 minutes -> stale lock must recover
            stale_ts = (datetime.now(timezone.utc) - timedelta(minutes=45)).isoformat()
            with transaction(db_path) as conn:
                conn.execute(
                    "UPDATE job_runs SET started_at_utc = ? WHERE job_name = 'eod_digest';",
                    (stale_ts,),
                )
            self.assertTrue(acquire_job_lock(db_path, "eod_digest", "2026-12-15", stale_after_minutes=30))

            conn = get_connection(db_path)
            audit = conn.execute(
                "SELECT action FROM audit_log WHERE action = 'STALE_LOCK_RECOVERED';"
            ).fetchall()
            conn.close()
            self.assertEqual(len(audit), 1)

    def test_p1c_normalized_rss_utc_dates(self):
        self.assertEqual(
            normalize_rss_pubdate("Mon, 14 Dec 2026 10:30:00 +0530"),
            "2026-12-14T05:00:00+00:00",
        )
        self.assertEqual(normalize_rss_pubdate(None), "UNKNOWN")
        self.assertEqual(normalize_rss_pubdate("not-a-date"), "UNKNOWN")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            xml_text = """<?xml version="1.0" encoding="UTF-8"?>
            <rss><channel>
              <item><title>RELIANCE Q3 profit jump</title><link>https://example.com/1</link><pubDate>Mon, 14 Dec 2026 10:30:00 +0530</pubDate></item>
              <item><title>INFY order win</title><link>https://example.com/2</link></item>
            </channel></rss>"""
            items = parse_rss_xml(db_path, xml_text)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0].published_at_utc, "2026-12-14T05:00:00+00:00")
            self.assertEqual(items[1].published_at_utc, "UNKNOWN")

    def test_p1d_point_in_time_universe_membership(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            upsert_instrument(
                db_path,
                Instrument("INE001", "Co One", nse_symbol="CO1"),
            )
            upsert_instrument(
                db_path,
                Instrument("INE002", "Co Two", nse_symbol="CO2"),
            )
            record_universe_membership(db_path, "NIFTY50", "INE001", "2025-01-01", "2026-06-30")
            record_universe_membership(db_path, "NIFTY50", "INE002", "2026-07-01", None)

            early = [i.nse_symbol for i in get_universe_as_of(db_path, "NIFTY50", "2026-01-15")]
            late = [i.nse_symbol for i in get_universe_as_of(db_path, "NIFTY50", "2026-08-01")]
            self.assertEqual(early, ["CO1"])
            self.assertEqual(late, ["CO2"])


if __name__ == "__main__":
    unittest.main()
