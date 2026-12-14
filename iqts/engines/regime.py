"""Market-Regime Detection Engine (Section 5.6)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from iqts.data.reader import load_daily_series
from iqts.indicators.technical import ema, realized_volatility_annualized
from iqts.universe.security_master import list_instruments, resolve_symbol


@dataclass(frozen=True)
class RegimeAssessment:
    regime: str  # BULLISH, BEARISH, SIDEWAYS, HIGH_VOLATILITY, INSUFFICIENT_DATA
    benchmark_symbol: str
    benchmark_close: float | None
    benchmark_ema200: float | None
    breadth_above_ema50_pct: float | None
    realized_vol_20d_pct: float | None
    data_timestamp_utc: str | None
    reason: str


def assess_market_regime(
    db_path: Path,
    benchmark_symbol: str = "NIFTY50",
    high_vol_threshold_pct: float = 24.0,
) -> RegimeAssessment:
    """Classify broad market regime from benchmark EMA200, breadth, and realized volatility."""
    bench_inst = resolve_symbol(db_path, benchmark_symbol)
    if bench_inst is None:
        return RegimeAssessment(
            regime="INSUFFICIENT_DATA",
            benchmark_symbol=benchmark_symbol,
            benchmark_close=None,
            benchmark_ema200=None,
            breadth_above_ema50_pct=None,
            realized_vol_20d_pct=None,
            data_timestamp_utc=None,
            reason=f"Benchmark {benchmark_symbol} not found in Security Master.",
        )

    bench_series = load_daily_series(db_path, bench_inst.instrument_id, limit=260)
    if bench_series is None or len(bench_series.closes) < 200:
        n = len(bench_series.closes) if bench_series else 0
        return RegimeAssessment(
            regime="INSUFFICIENT_DATA",
            benchmark_symbol=benchmark_symbol,
            benchmark_close=bench_series.closes[-1] if bench_series else None,
            benchmark_ema200=None,
            breadth_above_ema50_pct=None,
            realized_vol_20d_pct=None,
            data_timestamp_utc=bench_series.timestamps_utc[-1] if bench_series else None,
            reason=f"Benchmark has {n}/200 required daily bars.",
        )

    b_close = bench_series.closes[-1]
    b_ema200 = ema(bench_series.closes, 200)
    b_vol = realized_volatility_annualized(bench_series.closes, 20)
    ts_utc = bench_series.timestamps_utc[-1]

    # Universe breadth (% of active liquid stocks above EMA50)
    above_50 = 0
    evaluated = 0
    for inst in list_instruments(db_path, liquid_only=True):
        if inst.instrument_type == "INDEX":
            continue
        s = load_daily_series(db_path, inst.instrument_id, limit=100)
        if s is None or len(s.closes) < 50:
            continue
        e50 = ema(s.closes, 50)
        if e50 is not None:
            evaluated += 1
            if s.closes[-1] > e50:
                above_50 += 1

    breadth_pct = (above_50 / evaluated * 100.0) if evaluated > 0 else None

    if b_vol is not None and b_vol >= high_vol_threshold_pct:
        regime = "HIGH_VOLATILITY"
        reason = f"20d realized volatility {b_vol:.1f}% >= {high_vol_threshold_pct:.1f}%."
    elif b_ema200 is not None and b_close > b_ema200 and (breadth_pct is None or breadth_pct >= 55.0):
        regime = "BULLISH"
        reason = "Benchmark above EMA200 with supportive breadth."
    elif b_ema200 is not None and b_close < b_ema200 and (breadth_pct is None or breadth_pct <= 45.0):
        regime = "BEARISH"
        reason = "Benchmark below EMA200 with weak breadth."
    else:
        regime = "SIDEWAYS"
        reason = "Mixed trend and breadth signals."

    return RegimeAssessment(
        regime=regime,
        benchmark_symbol=benchmark_symbol,
        benchmark_close=round(b_close, 2),
        benchmark_ema200=round(b_ema200, 2) if b_ema200 else None,
        breadth_above_ema50_pct=round(breadth_pct, 1) if breadth_pct is not None else None,
        realized_vol_20d_pct=round(b_vol, 2) if b_vol is not None else None,
        data_timestamp_utc=ts_utc,
        reason=reason,
    )
