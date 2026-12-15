"""Cross-Sectional Market Breadth & Sector Rotation Engine (v0.9.0)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from iqts.data.reader import load_daily_series
from iqts.indicators.technical import ema, period_return
from iqts.universe.security_master import list_instruments


@dataclass(frozen=True)
class SectorBreadthRow:
    sector: str
    stock_count: int
    avg_20d_ret_pct: float
    above_ema50_pct: float


@dataclass(frozen=True)
class MarketBreadthReport:
    sample_size: int
    advances: int
    declines: int
    unchanged: int
    pct_above_ema20: float
    pct_above_ema50: float
    pct_above_ema200: float
    highs_52w: int
    lows_52w: int
    sectors: list[SectorBreadthRow]


def compute_market_breadth(db_path: Path, allow_demo: bool = False) -> MarketBreadthReport:
    """Compute cross-sectional market breadth and sector rotation across liquid equities."""
    instruments = [
        inst
        for inst in list_instruments(db_path, liquid_only=True)
        if inst.instrument_type == "EQ" and inst.trading_status == "ACTIVE"
    ]

    advances = declines = unchanged = 0
    above20 = above50 = above200 = 0
    highs_52w = lows_52w = 0
    eligible = 0
    sector_buckets: dict[str, list[tuple[float, bool]]] = defaultdict(list)

    for inst in instruments:
        s = load_daily_series(db_path, inst.instrument_id, allow_demo=allow_demo)
        if not s or len(s.closes) < 55:
            continue
        eligible += 1
        closes = s.closes
        last_c = closes[-1]
        prev_c = closes[-2]
        if last_c > prev_c:
            advances += 1
        elif last_c < prev_c:
            declines += 1
        else:
            unchanged += 1

        e20 = ema(closes, 20)
        e50 = ema(closes, 50)
        is_ab50 = e50 is not None and last_c > e50
        if e20 is not None and last_c > e20:
            above20 += 1
        if is_ab50:
            above50 += 1
        if len(closes) >= 200:
            e200 = ema(closes, 200)
            if e200 is not None and last_c > e200:
                above200 += 1

        lookback = closes[-252:] if len(closes) >= 252 else closes
        if last_c >= max(lookback) * 0.995:
            highs_52w += 1
        elif last_c <= min(lookback) * 1.005:
            lows_52w += 1

        ret20 = period_return(closes, 20) or 0.0
        sector_buckets[inst.sector or "Unknown"].append((ret20, is_ab50))

    if eligible == 0:
        return MarketBreadthReport(0, 0, 0, 0, 0.0, 0.0, 0.0, 0, 0, [])

    sectors: list[SectorBreadthRow] = []
    for sec, items in sector_buckets.items():
        n = len(items)
        avg_r = round(sum(x[0] for x in items) / n, 2)
        ab50 = round(sum(1 for x in items if x[1]) / n * 100.0, 1)
        sectors.append(SectorBreadthRow(sec, n, avg_r, ab50))
    sectors.sort(key=lambda r: (r.avg_20d_ret_pct, r.above_ema50_pct), reverse=True)

    return MarketBreadthReport(
        sample_size=eligible,
        advances=advances,
        declines=declines,
        unchanged=unchanged,
        pct_above_ema20=round(above20 / eligible * 100.0, 1),
        pct_above_ema50=round(above50 / eligible * 100.0, 1),
        pct_above_ema200=round(above200 / eligible * 100.0, 1),
        highs_52w=highs_52w,
        lows_52w=lows_52w,
        sectors=sectors,
    )
