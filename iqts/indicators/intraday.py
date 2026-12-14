"""Intraday technical calculations: Session VWAP and Opening Range."""

from __future__ import annotations

from datetime import datetime, time
from typing import Sequence

from iqts.data.calendar import IST


def session_vwap(
    timestamps_utc: Sequence[str],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    volumes: Sequence[float],
) -> float | None:
    """Compute cumulative session VWAP for the latest IST trading date in the series."""
    n = len(closes)
    if n == 0 or not (len(timestamps_utc) == len(highs) == len(lows) == len(volumes) == n):
        return None

    latest_date = datetime.fromisoformat(timestamps_utc[-1]).astimezone(IST).date()
    cum_pv = 0.0
    cum_vol = 0.0
    for ts, h, l, c, v in zip(timestamps_utc, highs, lows, closes, volumes):
        dt_ist = datetime.fromisoformat(ts).astimezone(IST)
        if dt_ist.date() != latest_date:
            continue
        typical = (h + l + c) / 3.0
        cum_pv += typical * v
        cum_vol += v

    if cum_vol <= 0.0:
        return None
    return cum_pv / cum_vol


def opening_range(
    timestamps_utc: Sequence[str],
    highs: Sequence[float],
    lows: Sequence[float],
    range_minutes: int = 15,
) -> tuple[float, float] | None:
    """Return (or_high, or_low) for the opening window [09:15, 09:15 + range_minutes) IST."""
    if not timestamps_utc or len(highs) != len(timestamps_utc) or len(lows) != len(timestamps_utc):
        return None

    latest_date = datetime.fromisoformat(timestamps_utc[-1]).astimezone(IST).date()
    start_t = time(9, 15)
    end_min_total = 9 * 60 + 15 + range_minutes
    end_t = time(end_min_total // 60, end_min_total % 60)

    or_highs: list[float] = []
    or_lows: list[float] = []
    for ts, h, l in zip(timestamps_utc, highs, lows):
        dt_ist = datetime.fromisoformat(ts).astimezone(IST)
        if dt_ist.date() != latest_date:
            continue
        t = dt_ist.time()
        if start_t <= t < end_t:
            or_highs.append(h)
            or_lows.append(l)

    if not or_highs:
        return None
    return max(or_highs), min(or_lows)
