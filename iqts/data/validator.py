"""OHLCV market data quality engine (Section 4.3)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from iqts.data.calendar import IST, is_trading_day
from iqts.database.connection import transaction


@dataclass(frozen=True)
class OHLCVBar:
    instrument_id: str
    exchange: str
    timeframe: str
    market_timestamp_utc: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    adjustment_status: str  # "ADJUSTED" or "UNADJUSTED"
    provider: str
    source_reference: str = ""
    currency: str = "INR"


@dataclass(frozen=True)
class ValidationReport:
    valid_bars: list[OHLCVBar] = field(default_factory=list)
    rejected_count: int = 0
    issues: list[str] = field(default_factory=list)
    data_quality_score: int = 100


def validate_bars(
    bars: Iterable[OHLCVBar],
    holidays: dict[str, str] | None = None,
    jump_threshold_pct: float = 35.0,
) -> ValidationReport:
    """Validate OHLCV bars for integrity, duplicates, session dates, and corporate-action jumps."""
    seen_keys: set[tuple[str, str, str, str, str]] = set()
    valid: list[OHLCVBar] = []
    issues: list[str] = []
    rejected = 0

    sorted_bars = sorted(bars, key=lambda b: b.market_timestamp_utc)
    prev_close: dict[tuple[str, str], float] = {}

    for idx, bar in enumerate(sorted_bars):
        if bar.adjustment_status not in {"ADJUSTED", "UNADJUSTED"}:
            rejected += 1
            issues.append(f"Bar {idx}: invalid adjustment_status={bar.adjustment_status}")
            continue

        nums = (bar.open, bar.high, bar.low, bar.close, bar.volume)
        if any(math.isnan(v) or math.isinf(v) for v in nums):
            rejected += 1
            issues.append(f"Bar {idx}: NaN or Inf value")
            continue

        if bar.open <= 0 or bar.high <= 0 or bar.low <= 0 or bar.close <= 0:
            rejected += 1
            issues.append(f"Bar {idx}: non-positive OHLC price")
            continue

        if bar.volume < 0:
            rejected += 1
            issues.append(f"Bar {idx}: negative volume")
            continue

        if bar.high < bar.low:
            rejected += 1
            issues.append(f"Bar {idx}: high < low")
            continue

        if not (bar.low <= bar.open <= bar.high and bar.low <= bar.close <= bar.high):
            rejected += 1
            issues.append(f"Bar {idx}: open/close outside [low, high]")
            continue

        ts_utc = bar.market_timestamp_utc.astimezone(timezone.utc)
        dedup_key = (bar.instrument_id, bar.exchange, bar.timeframe, ts_utc.isoformat(), bar.adjustment_status)
        if dedup_key in seen_keys:
            rejected += 1
            issues.append(f"Bar {idx}: duplicate timestamp {ts_utc.isoformat()}")
            continue
        seen_keys.add(dedup_key)

        ist_date = ts_utc.astimezone(IST).date()
        if not is_trading_day(ist_date, holidays):
            rejected += 1
            issues.append(f"Bar {idx}: non-trading day {ist_date.isoformat()}")
            continue

        # Flag large single-bar discontinuity (possible unadjusted split/bonus)
        last_c = prev_close.get((bar.instrument_id, bar.exchange))
        if last_c is not None and last_c > 0:
            pct_move = abs(bar.close - last_c) / last_c * 100.0
            if pct_move > jump_threshold_pct and bar.adjustment_status == "UNADJUSTED":
                issues.append(
                    f"Bar {idx}: {pct_move:.1f}% discontinuity on UNADJUSTED data ({ist_date})"
                )

        prev_close[(bar.instrument_id, bar.exchange)] = bar.close
        valid.append(bar)

    total = len(valid) + rejected
    score = 100 if total == 0 else max(0, round((len(valid) / total) * 100) - (len(issues) - rejected) * 5)
    return ValidationReport(
        valid_bars=valid,
        rejected_count=rejected,
        issues=issues,
        data_quality_score=max(0, min(100, score)),
    )


def log_data_quality_issues(
    db_path: Path,
    provider: str,
    symbol: str,
    issues: list[str],
    severity: str = "WARNING",
) -> None:
    if not issues:
        return
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        for issue in issues[:50]:
            conn.execute(
                """
                INSERT INTO data_quality_log (provider, symbol, issue_type, severity, details, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (provider, symbol, "BAR_VALIDATION", severity, issue, now_utc),
            )
