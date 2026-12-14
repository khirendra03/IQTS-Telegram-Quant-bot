"""NSE/BSE exchange trading calendar and IST market-session checks."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:  # pragma: no cover
    IST = timezone(timedelta(hours=5, minutes=30), name="IST")
MARKET_OPEN_IST = time(9, 15)
MARKET_CLOSE_IST = time(15, 30)


def is_trading_day(d: date, holidays: dict[str, str] | None = None) -> bool:
    """Return True if date is Mon-Fri and not an exchange holiday."""
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    if holidays and d.isoformat() in holidays:
        return False
    return True


def is_market_open(now_dt: datetime | None = None, holidays: dict[str, str] | None = None) -> bool:
    """Return True if NSE/BSE regular equity session is open at now_dt (IST)."""
    dt = (now_dt or datetime.now(IST)).astimezone(IST)
    if not is_trading_day(dt.date(), holidays):
        return False
    return MARKET_OPEN_IST <= dt.time() <= MARKET_CLOSE_IST


def latest_expected_trading_date(
    ref_dt: datetime | None = None,
    holidays: dict[str, str] | None = None,
) -> date:
    """Return the most recent completed (or today's post-close) trading date in IST."""
    dt = (ref_dt or datetime.now(IST)).astimezone(IST)
    candidate = dt.date()
    if is_trading_day(candidate, holidays) and dt.time() >= MARKET_CLOSE_IST:
        return candidate
    candidate -= timedelta(days=1)
    while not is_trading_day(candidate, holidays):
        candidate -= timedelta(days=1)
    return candidate


def next_trading_date(
    ref_date: date | None = None,
    holidays: dict[str, str] | None = None,
) -> date:
    candidate = (ref_date or datetime.now(IST).date()) + timedelta(days=1)
    while not is_trading_day(candidate, holidays):
        candidate += timedelta(days=1)
    return candidate
