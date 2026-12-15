"""Read validated OHLCV series from SQLite market_bars with exchange & demo-data isolation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from iqts.database.connection import get_connection


@dataclass(frozen=True)
class BarSeries:
    instrument_id: str
    symbol: str
    exchange: str
    sector: str
    timestamps_utc: list[str]
    opens: list[float]
    highs: list[float]
    lows: list[float]
    closes: list[float]
    volumes: list[float]
    min_quality_score: int
    provider: str


def load_daily_series(
    db_path: Path,
    instrument_id: str,
    adjustment_status: str = "AUTO",
    limit: int = 300,
    allow_demo: bool = False,
    exchange: str | None = None,
) -> BarSeries | None:
    """Load chronological daily bars for a specific exchange without mixing ADJUSTED and UNADJUSTED series."""
    conn = get_connection(db_path)
    try:
        sym_row = conn.execute(
            "SELECT instrument_id, nse_symbol, bse_code, exchange_primary, sector FROM symbols WHERE instrument_id = ?;",
            (instrument_id,),
        ).fetchone()
        if not sym_row:
            return None

        target_exchange = (exchange or sym_row["exchange_primary"] or "NSE").upper()
        demo_clause = "" if allow_demo else "AND provider != 'synthetic_demo'"
        statuses = ("ADJUSTED", "UNADJUSTED") if adjustment_status.upper() == "AUTO" else (adjustment_status,)
        rows = []
        for st in statuses:
            rows = conn.execute(
                f"""
                SELECT market_timestamp_utc, open, high, low, close, volume, data_quality_score, provider
                FROM market_bars
                WHERE instrument_id = ? AND exchange = ? AND timeframe = '1d' AND adjustment_status = ? {demo_clause}
                ORDER BY market_timestamp_utc DESC
                LIMIT ?;
                """,
                (instrument_id, target_exchange, st, int(limit)),
            ).fetchall()
            if rows:
                break
    finally:
        conn.close()

    if not rows:
        return None

    rows = list(reversed(rows))
    return BarSeries(
        instrument_id=instrument_id,
        symbol=sym_row["nse_symbol"] or sym_row["bse_code"] or instrument_id,
        exchange=target_exchange,
        sector=sym_row["sector"] or "Unclassified",
        timestamps_utc=[str(r["market_timestamp_utc"]) for r in rows],
        opens=[float(r["open"]) for r in rows],
        highs=[float(r["high"]) for r in rows],
        lows=[float(r["low"]) for r in rows],
        closes=[float(r["close"]) for r in rows],
        volumes=[float(r["volume"]) for r in rows],
        min_quality_score=min(int(r["data_quality_score"]) for r in rows),
        provider=str(rows[-1]["provider"]),
    )


def load_intraday_series(
    db_path: Path,
    instrument_id: str,
    timeframe: str = "5m",
    limit: int = 150,
    allow_demo: bool = False,
    exchange: str | None = None,
) -> BarSeries | None:
    """Load chronological intraday bars (5m/15m) for a specific exchange."""
    conn = get_connection(db_path)
    try:
        sym_row = conn.execute(
            "SELECT instrument_id, nse_symbol, bse_code, exchange_primary, sector FROM symbols WHERE instrument_id = ?;",
            (instrument_id,),
        ).fetchone()
        if not sym_row:
            return None

        target_exchange = (exchange or sym_row["exchange_primary"] or "NSE").upper()
        demo_clause = "" if allow_demo else "AND provider != 'synthetic_demo'"
        rows = conn.execute(
            f"""
            SELECT market_timestamp_utc, open, high, low, close, volume, data_quality_score, provider
            FROM market_bars
            WHERE instrument_id = ? AND exchange = ? AND timeframe = ? {demo_clause}
            ORDER BY market_timestamp_utc DESC
            LIMIT ?;
            """,
            (instrument_id, target_exchange, timeframe, int(limit)),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return None

    rows = list(reversed(rows))
    return BarSeries(
        instrument_id=instrument_id,
        symbol=sym_row["nse_symbol"] or sym_row["bse_code"] or instrument_id,
        exchange=target_exchange,
        sector=sym_row["sector"] or "Unclassified",
        timestamps_utc=[str(r["market_timestamp_utc"]) for r in rows],
        opens=[float(r["open"]) for r in rows],
        highs=[float(r["high"]) for r in rows],
        lows=[float(r["low"]) for r in rows],
        closes=[float(r["close"]) for r in rows],
        volumes=[float(r["volume"]) for r in rows],
        min_quality_score=min(int(r["data_quality_score"]) for r in rows),
        provider=str(rows[-1]["provider"]),
    )
