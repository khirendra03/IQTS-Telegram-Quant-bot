"""Populate synthetic daily OHLCV bars (strictly for testing/demo of v0.3 scanners)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.calendar import IST, is_trading_day
from iqts.data.validator import OHLCVBar, validate_bars
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import list_instruments, seed_universe_from_config


def generate_synthetic_bars(
    instrument_id: str,
    exchange: str,
    start_price: float,
    daily_drift: float,
    breakout_last_bar: bool,
    holidays: dict[str, str],
    trading_days: int = 230,
) -> list[OHLCVBar]:
    dates: list[date] = []
    d = date(2026, 12, 11)
    while len(dates) < trading_days:
        if is_trading_day(d, holidays):
            dates.append(d)
        d -= timedelta(days=1)
    dates.reverse()

    bars: list[OHLCVBar] = []
    price = start_price
    for i, td in enumerate(dates):
        is_last = i == len(dates) - 1
        step = daily_drift + (0.035 if (is_last and breakout_last_bar) else 0.0)
        open_p = round(price, 2)
        close_p = round(price * (1.0 + step), 2)
        high_p = round(max(open_p, close_p) * 1.01, 2)
        low_p = round(min(open_p, close_p) * 0.99, 2)
        vol = 500000.0 if (is_last and breakout_last_bar) else 200000.0
        ts_utc = datetime.combine(td, time(15, 30), tzinfo=IST).astimezone(timezone.utc)
        bars.append(
            OHLCVBar(
                instrument_id=instrument_id,
                exchange=exchange,
                timeframe="1d",
                market_timestamp_utc=ts_utc,
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=vol,
                adjustment_status="ADJUSTED",
                provider="synthetic_demo",
                source_reference="load_sample_data.py",
            )
        )
        price = close_p
    return bars


def main() -> None:
    cfg = load_config(require_token=False)
    demo_db = cfg.db_path.parent / "iqts_demo.db"
    run_migrations(demo_db)
    seed_universe_from_config(demo_db, cfg.seed_universe)
    now_utc = datetime.now(timezone.utc).isoformat()

    total_bars = 0
    for idx, inst in enumerate(list_instruments(demo_db, liquid_only=True)):
        drift = 0.0018 if inst.instrument_type == "INDEX" else (0.0025 if idx % 2 == 0 else -0.0005)
        brk = inst.instrument_type != "INDEX" and idx % 2 == 0
        bars = generate_synthetic_bars(
            instrument_id=inst.instrument_id,
            exchange=inst.exchange_primary,
            start_price=22000.0 if inst.instrument_type == "INDEX" else 1000.0 + idx * 150.0,
            daily_drift=drift,
            breakout_last_bar=brk,
            holidays=cfg.holidays,
        )
        rep = validate_bars(bars, holidays=cfg.holidays)
        with transaction(demo_db) as conn:
            for b in rep.valid_bars:
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency,
                        adjustment_status, provider, data_quality_status,
                        data_quality_score, source_reference, retrieved_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(instrument_id, exchange, timeframe, market_timestamp_utc, adjustment_status)
                    DO UPDATE SET close = excluded.close, high = excluded.high, low = excluded.low, volume = excluded.volume;
                    """,
                    (
                        b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                        b.open, b.high, b.low, b.close, b.volume, b.currency,
                        b.adjustment_status, b.provider, "VALIDATED", 100, b.source_reference, now_utc,
                    ),
                )
        total_bars += len(rep.valid_bars)
    print(f"Loaded {total_bars} synthetic demo bars into {demo_db}")


if __name__ == "__main__":
    main()
