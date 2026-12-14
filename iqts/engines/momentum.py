"""Engine 3: 100-Point Momentum & Breakout Universe Ranker."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from iqts.data.reader import load_daily_series
from iqts.indicators.technical import (
    atr,
    ema,
    period_return,
    prior_donchian_high,
    relative_strength_excess,
    relative_volume,
    rsi,
)
from iqts.universe.security_master import list_instruments, resolve_symbol


@dataclass(frozen=True)
class MomentumRankRow:
    symbol: str
    sector: str
    close: float
    score: int
    ret_50d_pct: float
    ret_126d_pct: float
    rs_126_pct: float
    rsi14: float
    is_breakout: bool
    losing_momentum: bool


@dataclass(frozen=True)
class MomentumReport:
    top_momentum: list[MomentumRankRow]
    top_breakouts: list[MomentumRankRow]
    losing_momentum: list[MomentumRankRow]
    sector_strength: list[tuple[str, float, int]]


def run_momentum_ranker(
    db_path: Path,
    benchmark_symbol: str = "NIFTY50",
) -> MomentumReport:
    """Rank active liquid stocks using the Section 3 Engine 3 100-point model."""
    bench_inst = resolve_symbol(db_path, benchmark_symbol)
    bench_series = load_daily_series(db_path, bench_inst.instrument_id, limit=260) if bench_inst else None

    rows: list[MomentumRankRow] = []
    sector_scores: dict[str, list[int]] = defaultdict(list)

    for inst in list_instruments(db_path, liquid_only=True):
        if inst.instrument_type == "INDEX":
            continue
        s = load_daily_series(db_path, inst.instrument_id, limit=260)
        if s is None or len(s.closes) < 200:
            continue

        c = s.closes[-1]
        e20 = ema(s.closes, 20)
        e50 = ema(s.closes, 50)
        e200 = ema(s.closes, 200)
        r50 = period_return(s.closes, 50)
        r126 = period_return(s.closes, 126)
        rsi14 = rsi(s.closes, 14)
        atr14 = atr(s.highs, s.lows, s.closes, 14)
        prev_20_hi = prior_donchian_high(s.highs, 20)
        rvol = relative_volume(s.volumes, 20)
        rs_ex = (
            relative_strength_excess(s.closes, bench_series.closes, 126)
            if bench_series is not None
            else r126
        )

        if None in (e20, e50, e200, r50, r126, rsi14, atr14, prev_20_hi, rvol):
            continue

        assert e20 is not None and e50 is not None and e200 is not None
        assert r50 is not None and r126 is not None and rsi14 is not None
        assert atr14 is not None and prev_20_hi is not None and rvol is not None

        score = 0
        # 1. Relative strength (25)
        if rs_ex is not None:
            if rs_ex >= 0.15:
                score += 25
            elif rs_ex >= 0.05:
                score += 18
            elif rs_ex > 0:
                score += 10

        # 2. Medium-term momentum (20)
        if r50 > 0.10 and r126 > 0.15:
            score += 20
        elif r50 > 0 and r126 > 0:
            score += 12

        # 3. Trend strength EMA20/50/200 (20)
        if c > e20 > e50 > e200:
            score += 20
        elif c > e50 > e200:
            score += 14
        elif c > e200:
            score += 7

        # 4. Breakout confirmation (15)
        is_brk = c > prev_20_hi
        hi_52w = max(s.highs[-252:]) if len(s.highs) >= 252 else max(s.highs)
        near_52w = (c / hi_52w) >= 0.92 if hi_52w > 0 else False
        if is_brk:
            score += 15
        elif near_52w:
            score += 8

        # 5. Volume expansion (10)
        if rvol >= 1.5:
            score += 10
        elif rvol >= 1.1:
            score += 5

        # 6. Volatility quality ATR% (10)
        atr_pct = (atr14 / c) * 100.0 if c > 0 else 99.0
        if 1.0 <= atr_pct <= 4.0:
            score += 10
        elif atr_pct < 6.0:
            score += 5

        losing = (c < e50) or (r50 < 0 and rsi14 < 45)
        row = MomentumRankRow(
            symbol=s.symbol,
            sector=s.sector,
            close=round(c, 2),
            score=score,
            ret_50d_pct=round(r50 * 100.0, 2),
            ret_126d_pct=round(r126 * 100.0, 2),
            rs_126_pct=round((rs_ex or 0.0) * 100.0, 2),
            rsi14=round(rsi14, 1),
            is_breakout=is_brk,
            losing_momentum=losing,
        )
        rows.append(row)
        sector_scores[s.sector].append(score)

    top_mom = sorted(rows, key=lambda r: r.score, reverse=True)[:10]
    top_brk = sorted([r for r in rows if r.is_breakout], key=lambda r: r.score, reverse=True)[:10]
    losing_list = sorted([r for r in rows if r.losing_momentum], key=lambda r: r.score)[:10]
    sec_rank = sorted(
        [(sec, round(sum(vals) / len(vals), 1), len(vals)) for sec, vals in sector_scores.items()],
        key=lambda x: x[1],
        reverse=True,
    )
    return MomentumReport(
        top_momentum=top_mom,
        top_breakouts=top_brk,
        losing_momentum=losing_list,
        sector_strength=sec_rank,
    )
