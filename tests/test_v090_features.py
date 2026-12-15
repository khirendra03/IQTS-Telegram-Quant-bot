"""Unit tests for v0.9.0 features: F&O UDiFF/PCR/Max-Pain, Breadth, Signal Lifecycle, Walk-Forward Format, Dashboard."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from iqts.core.config import load_config
from iqts.core.contracts import DataQuality, ExecutionMode, SignalContract, SignalSide, persist_immutable_signal, register_strategy_version, transition_signal_status
from iqts.data.calendar import IST
from iqts.data.providers.nse_fo import analyze_fo_symbol, import_nse_fo_udiff_zip
from iqts.database.connection import get_connection, transaction
from iqts.database.migrations import run_migrations
from iqts.engines.breadth import compute_market_breadth
from iqts.telegram.formatters import format_breadth_text, format_fo_text
from iqts.universe.security_master import list_instruments, seed_universe_from_config
from iqts.web.dashboard import build_dashboard_snapshot, create_dashboard_server, render_dashboard_html
from scripts.load_sample_data import generate_synthetic_bars


class TestV090Features(unittest.TestCase):
    def test_nse_fo_udiff_import_pcr_and_max_pain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "iqts.db"
            run_migrations(db_path)

            csv_data = "\n".join([
                "TradDt,TckrSymb,FinInstrmTp,XpryDt,StrkPric,OptnTp,ClsPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol",
                "2026-12-15,NIFTY,IDO,2026-12-24,24000,CE,250.0,100000,5000,12000",
                "2026-12-15,NIFTY,IDO,2026-12-24,24500,CE,90.0,300000,25000,40000",
                "2026-12-15,NIFTY,IDO,2026-12-24,24000,PE,110.0,400000,30000,50000",
                "2026-12-15,NIFTY,IDO,2026-12-24,24500,PE,320.0,100000,2000,10000",
                "2026-12-15,NIFTY,IDF,2026-12-24,0,XX,24200.0,500000,15000,60000",
            ])
            zpath = root / "fo_udiff.csv.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("BhavCopy_NSE_FO_test.csv", csv_data)

            rep = import_nse_fo_udiff_zip(db_path, zpath)
            self.assertEqual(rep.status, "SUCCESS")
            self.assertEqual(rep.records_saved, 5)
            self.assertEqual(len(rep.sha256), 64)

            fo = analyze_fo_symbol(db_path, "NIFTY")
            self.assertIsNotNone(fo)
            assert fo is not None
            self.assertEqual(fo.total_call_oi, 400000)
            self.assertEqual(fo.total_put_oi, 500000)
            self.assertEqual(fo.pcr_oi, 1.25)
            self.assertEqual(fo.top_call_oi_strike, 24500.0)
            self.assertEqual(fo.top_put_oi_strike, 24000.0)
            self.assertEqual(fo.max_pain_strike, 24000.0)
            self.assertEqual(fo.futures_oi, 500000)
            self.assertIn("<b>PCR (OI)</b>: <code>1.25</code>", format_fo_text(fo, "NIFTY"))

    def test_signal_lifecycle_transitions_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            with transaction(db_path) as conn:
                register_strategy_version(conn, "swing_breakout_v1", "Swing Breakout", "1.0.0", "SWING", "PAPER", {})
            contract = SignalContract(
                signal_id="SIG_TEST_090",
                strategy_id="swing_breakout_v1",
                strategy_version="1.0.0",
                instrument_id="NSE:RELIANCE",
                symbol="RELIANCE",
                exchange="NSE",
                timeframe="1d",
                side=SignalSide.BUY,
                entry_price_paise=250000,
                stop_loss_paise=240000,
                target_price_paise=270000,
                score=Decimal("85.0"),
                data_quality=DataQuality.VALID,
                execution_mode=ExecutionMode.PAPER,
                generated_at_ist=datetime(2026, 12, 15, 16, 0, tzinfo=IST),
                data_asof_ist=datetime(2026, 12, 15, 15, 30, tzinfo=IST),
                valid_until_ist=None,
                source_hash="src123",
                configuration_hash="abc123",
            )
            self.assertTrue(persist_immutable_signal(db_path, contract, "VALIDATED", 100))
            ok, msg = transition_signal_status(db_path, "SIG_TEST_090", "APPROVED", "Manual review pass")
            self.assertTrue(ok, msg)

            # Invalid transition APPROVED -> VALIDATED should be rejected
            ok_bad, _ = transition_signal_status(db_path, "SIG_TEST_090", "VALIDATED", "Should fail")
            self.assertFalse(ok_bad)

            conn = get_connection(db_path)
            evts = conn.execute("SELECT to_status FROM signal_events WHERE signal_id = 'SIG_TEST_090' ORDER BY id ASC;").fetchall()
            conn.close()
            self.assertEqual([r["to_status"] for r in evts], ["VALIDATED", "APPROVED"])

    def test_market_breadth_and_readonly_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "iqts.db"
            cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
            cfg_local = type(cfg)(**{**cfg.__dict__, "db_path": db_path, "backup_dir": root / "backups"})
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)
            now_utc = datetime.now(timezone.utc).isoformat()
            with transaction(db_path) as conn:
                for idx, inst in enumerate(list_instruments(db_path, liquid_only=True)):
                    bars = generate_synthetic_bars(
                        instrument_id=inst.instrument_id,
                        exchange=inst.exchange_primary,
                        start_price=1000.0 + idx * 50.0,
                        daily_drift=0.002 if idx % 2 == 0 else -0.001,
                        breakout_last_bar=False,
                        holidays=cfg.holidays,
                        trading_days=120,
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

            rep = compute_market_breadth(db_path, allow_demo=True)
            self.assertGreater(rep.sample_size, 0)
            self.assertIn("MARKET BREADTH", format_breadth_text(rep))

            snap = build_dashboard_snapshot(cfg_local)
            self.assertTrue(snap["read_only"])
            self.assertFalse(snap["live_execution_enabled"])
            html_doc = render_dashboard_html(snap)
            self.assertIn("READ-ONLY LOCALHOST", html_doc)

            with self.assertRaises(ValueError):
                create_dashboard_server(cfg_local, host="0.0.0.0", port=0)

            srv = create_dashboard_server(cfg_local, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/summary", timeout=3) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(payload["version"], cfg.version)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
