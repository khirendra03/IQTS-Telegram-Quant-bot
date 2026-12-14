"""Pure-Python technical indicator library for IQTS (Termux-safe, zero C-build deps)."""

from __future__ import annotations

import math
from typing import Sequence


def sma(values: Sequence[float], period: int) -> float | None:
    """Simple moving average of the last `period` values."""
    if period <= 0 or len(values) < period:
        return None
    return sum(values[-period:]) / float(period)


def ema_series(values: Sequence[float], period: int) -> list[float]:
    """Full EMA series seeded by SMA of the first `period` elements."""
    if period <= 0 or len(values) < period:
        return []
    k = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / float(period)
    out = [seed]
    for v in values[period:]:
        out.append((v - out[-1]) * k + out[-1])
    return out


def ema(values: Sequence[float], period: int) -> float | None:
    """Latest Exponential Moving Average value."""
    series = ema_series(values, period)
    return series[-1] if series else None


def rsi(closes: Sequence[float], period: int = 14) -> float | None:
    """Wilder's RSI(14)."""
    if period <= 0 or len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    avg_gain = sum(gains[:period]) / float(period)
    avg_loss = sum(losses[:period]) / float(period)

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / float(period)
        avg_loss = (avg_loss * (period - 1) + losses[i]) / float(period)

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> float | None:
    """Wilder's Average True Range."""
    n = len(closes)
    if period <= 0 or n < period + 1 or len(highs) != n or len(lows) != n:
        return None

    trs: list[float] = []
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)

    if len(trs) < period:
        return None

    curr_atr = sum(trs[:period]) / float(period)
    for tr in trs[period:]:
        curr_atr = (curr_atr * (period - 1) + tr) / float(period)
    return curr_atr


def prior_donchian_high(highs: Sequence[float], period: int = 20) -> float | None:
    """Highest high of the `period` bars immediately preceding the current bar."""
    if period <= 0 or len(highs) < period + 1:
        return None
    return max(highs[-(period + 1):-1])


def relative_volume(volumes: Sequence[float], period: int = 20) -> float | None:
    """Current volume divided by average of the prior `period` bars."""
    if period <= 0 or len(volumes) < period + 1:
        return None
    avg_prev = sum(volumes[-(period + 1):-1]) / float(period)
    if avg_prev <= 0.0:
        return None
    return volumes[-1] / avg_prev


def period_return(closes: Sequence[float], lookback: int) -> float | None:
    """Simple return over `lookback` bars: P_t / P_{t-lookback} - 1."""
    if lookback <= 0 or len(closes) <= lookback:
        return None
    prev = closes[-(lookback + 1)]
    if prev <= 0.0:
        return None
    return (closes[-1] / prev) - 1.0


def relative_strength_excess(
    stock_closes: Sequence[float],
    benchmark_closes: Sequence[float],
    lookback: int = 126,
) -> float | None:
    """Excess return of stock over benchmark: R_stock - R_benchmark."""
    r_stock = period_return(stock_closes, lookback)
    r_bench = period_return(benchmark_closes, lookback)
    if r_stock is None or r_bench is None:
        return None
    return r_stock - r_bench


def realized_volatility_annualized(closes: Sequence[float], lookback: int = 20) -> float | None:
    """Annualized close-to-close realized volatility (%) over `lookback` returns."""
    if lookback < 2 or len(closes) <= lookback:
        return None
    sub = closes[-(lookback + 1):]
    rets: list[float] = []
    for i in range(1, len(sub)):
        if sub[i - 1] <= 0 or sub[i] <= 0:
            return None
        rets.append(math.log(sub[i] / sub[i - 1]))
    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252.0) * 100.0
