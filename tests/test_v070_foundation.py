import tempfile
import unittest
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from iqts.core.config import load_config
from iqts.core.contracts import (
    DataQuality,
    ExecutionMode,
    SignalContract,
    SignalSide,
    compute_config_hash,
    persist_immutable_signal,
)
from iqts.core.scheduler import acquire_job_lock, complete_job_run, format_health_report, should_run_market_job
from iqts.data.calendar import IST
from iqts.data.providers.bse_bhavcopy import import_bse_bhavcopy
from iqts.data.providers.nse_udiff import import_nse_udiff_zip
from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection
from iqts.database.migrations import run_migrations
from iqts.security.auth import is_command_allowed
from iqts.universe.security_master import seed_universe_from_config

try:
    from iqts.telegram.bot import format_signal_drilldown, format_swing_page
except ImportError:
    format_signal_drilldown = format_swing_page = None


class TestV070Foundation(unittest.TestCase):
    def _setup(self, tmp: str):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        db_path = Path(tmp) / "iqts.db"
        run_migrations(db_path)
        seed_universe_from_config(db_path, cfg.seed_universe)
        return cfg, db_path

    def test_signal_contract_immutability_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, db_path = self._setup(tmp)
            now_ist = datetime(2026, 12, 15, 16, 0, tzinfo=IST)
            c = SignalContract(
                signal_id="IQTS-TEST-001",
                strategy_id="swing_breakout_v1",
                strategy_version="1.1.0",
                exchange="NSE",
                symbol="RELIANCE",
                instrument_id="INE002A01018",
                timeframe="1d",
                side=SignalSide.BUY,
                entry_price_paise=250000,
                stop_loss_paise=240000,
                target_price_paise=280000,
                score=Decimal("88"),
                data_quality=DataQuality.VALID,
                execution_mode=ExecutionMode.PAPER,
                generated_at_ist=now_ist,
                data_asof_ist=now_ist,
                valid_until_ist=None,
                source_hash="abc123",
                configuration_hash=compute_config_hash({"ema_fast": 50}),
            )
            with self.assertRaises(Exception):
                c.symbol = "TCS"  # type: ignore[misc]

            conn = get_connection(db_path)
            conn.execute(
                "INSERT INTO strategies (strategy_id, name, version, engine_type, eligibility, config_json, updated_at_utc) "
                "VALUES ('swing_breakout_v1', 'Swing', '1.1.0', 'SWING', 'PAPER_ELIGIBLE', '{}', '2026-12-15T00:00:00Z');"
            )
            conn.commit()
            conn.close()

            self.assertTrue(persist_immutable_signal(db_path, c, "VALIDATED", 100, evidence={"rs_126_pct": 12.5}))
            self.assertFalse(persist_immutable_signal(db_path, c, "VALIDATED", 100))

            if format_swing_page is not None and format_signal_drilldown is not None:
                page_txt, _ = format_swing_page(db_path, 0)
                self.assertIn("IQTS-TEST-001", page_txt)
                drill_txt, _ = format_signal_drilldown(db_path, "IQTS-TEST-001")
                self.assertIn("rs_126_pct: 12.5", drill_txt)

    def test_nse_udiff_and_bse_bhavcopy_importers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup(tmp)
            udiff_csv = (
                "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
                "2026-12-14,RELIANCE,EQ,INE002A01018,2500,2540,2490,2530,500000\n"
                "2026-12-14,RELIANCE,BE,INE002A01018,2500,2540,2490,2530,100\n"
            )
            uzip = Path(tmp) / "BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv.zip"
            with zipfile.ZipFile(uzip, "w") as zf:
                zf.writestr("BhavCopy_NSE_CM_0_0_0_20261214_F_0000.csv", udiff_csv)

            urep = import_nse_udiff_zip(db_path, uzip, holidays=cfg.holidays)
            self.assertEqual(urep.records_saved, 1)
            s_nse = load_daily_series(db_path, "INE002A01018", adjustment_status="UNADJUSTED", exchange="NSE")
            self.assertIsNotNone(s_nse)
            self.assertEqual(s_nse.closes[-1], 2530.0)

            bse_csv = Path(tmp) / "BhavCopy_BSE_CM_0_0_0_20261214_F_0000.csv"
            bse_csv.write_text(
                "TradDt,TckrSymb,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol\n"
                "2026-12-14,500325,INE002A01018,2501,2542,2491,2532,120000\n",
                encoding="utf-8",
            )
            brep = import_bse_bhavcopy(db_path, bse_csv, holidays=cfg.holidays)
            self.assertEqual(brep.records_saved, 1)
            s_bse = load_daily_series(db_path, "INE002A01018", adjustment_status="UNADJUSTED", exchange="BSE")
            self.assertIsNotNone(s_bse)
            self.assertEqual(s_bse.closes[-1], 2532.0)

    def test_holiday_scheduler_locking_and_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, db_path = self._setup(tmp)
            hol_dt = datetime(2026, 1, 26, 16, 30, tzinfo=IST)
            ok, reason = should_run_market_job("eod_data_sync", hol_dt, cfg.holidays, db_path)
            self.assertFalse(ok)
            self.assertEqual(reason, "EXCHANGE_HOLIDAY_OR_WEEKEND")

            td_dt = datetime(2026, 12, 14, 16, 30, tzinfo=IST)
            ok2, reason2 = should_run_market_job("eod_signal_digest", td_dt, cfg.holidays, db_path)
            self.assertFalse(ok2)
            self.assertEqual(reason2, "EOD_DATA_NOT_READY")

            self.assertTrue(acquire_job_lock(db_path, "pre_market_sync", "2026-12-14"))
            self.assertFalse(acquire_job_lock(db_path, "pre_market_sync", "2026-12-14"))
            complete_job_run(db_path, "pre_market_sync", "2026-12-14", "COMPLETED", "ok")
            self.assertFalse(acquire_job_lock(db_path, "pre_market_sync", "2026-12-14"))

            health = format_health_report(cfg.__class__(**{**cfg.__dict__, "db_path": db_path}))
            self.assertIn("DB Integrity: OK", health)

            ro_cfg = cfg.__class__(**{**cfg.__dict__, "read_only_mode": True, "allowed_user_ids": frozenset({1})})
            self.assertTrue(is_command_allowed("/health", 1, ro_cfg)[0])
            self.assertFalse(is_command_allowed("/importudiff", 1, ro_cfg)[0])


if __name__ == "__main__":
    unittest.main()
