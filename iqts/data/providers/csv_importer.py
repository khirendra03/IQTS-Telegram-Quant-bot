"""Permitted CSV / Bhavcopy OHLCV importer with validation and SQLite persistence."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.calendar import IST
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.universe.security_master import resolve_symbol


@dataclass(frozen=True)
class ImportSummary:
    inserted_or_updated: int
    rejected: int
    data_quality_score: int
    issues: list[str]


def _parse_timestamp_utc(raw: str) -> datetime:
    val = raw.strip()
    if len(val) == 10:  # YYYY-MM-DD EOD bar -> 15:30 IST
        dt = datetime.fromisoformat(val).replace(hour=15, minute=30, tzinfo=IST)
        return dt.astimezone(timezone.utc)
    dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def import_ohlcv_csv(
    db_path: Path,
    csv_path: Path,
    symbol_or_isin: str,
    exchange: str = "NSE",
    timeframe: str = "1d",
    adjustment_status: str = "ADJUSTED",
    provider: str = "csv_import",
    holidays: dict[str, str] | None = None,
) -> ImportSummary:
    """Parse, validate, and persist OHLCV bars from a CSV file."""
    inst = resolve_symbol(db_path, symbol_or_isin)
    if inst is None:
        raise ValueError(f"Unknown instrument '{symbol_or_isin}' in Security Master.")

    raw_bars: list[OHLCVBar] = []
    parse_issues: list[str] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row_num, row in enumerate(reader, start=1):
            norm = {k.strip().lower(): (v.strip() if v is not None else "") for k, v in row.items() if k}
            ts_raw = norm.get("timestamp") or norm.get("date") or norm.get("datetime") or ""
            try:
                ts_utc = _parse_timestamp_utc(ts_raw)
                bar = OHLCVBar(
                    instrument_id=inst.instrument_id,
                    exchange=exchange.upper(),
                    timeframe=timeframe,
                    market_timestamp_utc=ts_utc,
                    open=float(norm["open"]),
                    high=float(norm["high"]),
                    low=float(norm["low"]),
                    close=float(norm["close"]),
                    volume=float(norm.get("volume", 0) or 0),
                    adjustment_status=adjustment_status.upper(),
                    provider=provider,
                    source_reference=csv_path.name,
                )
                raw_bars.append(bar)
            except Exception as exc:
                parse_issues.append(f"Row {row_num}: parse error ({exc})")

    report = validate_bars(raw_bars, holidays=holidays)
    all_issues = parse_issues + report.issues
    total_rejected = len(parse_issues) + report.rejected_count

    if all_issues:
        log_data_quality_issues(db_path, provider, inst.instrument_id, all_issues)

    now_utc = datetime.now(timezone.utc).isoformat()
    if report.valid_bars:
        with transaction(db_path) as conn:
            for bar in report.valid_bars:
                conn.execute(
                    """
                    INSERT INTO market_bars (
                        instrument_id, exchange, timeframe, market_timestamp_utc,
                        open, high, low, close, volume, currency,
                        adjustment_status, provider, data_quality_status,
                        data_quality_score, source_reference, retrieved_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(instrument_id, exchange, timeframe, market_timestamp_utc, adjustment_status)
                    DO UPDATE SET
                        open = excluded.open,
                        high = excluded.high,
                        low = excluded.low,
                        close = excluded.close,
                        volume = excluded.volume,
                        provider = excluded.provider,
                        data_quality_status = excluded.data_quality_status,
                        data_quality_score = excluded.data_quality_score,
                        source_reference = excluded.source_reference,
                        retrieved_at_utc = excluded.retrieved_at_utc;
                    """,
                    (
                        bar.instrument_id,
                        bar.exchange,
                        bar.timeframe,
                        bar.market_timestamp_utc.isoformat(),
                        bar.open,
                        bar.high,
                        bar.low,
                        bar.close,
                        bar.volume,
                        bar.currency,
                        bar.adjustment_status,
                        bar.provider,
                        "VALIDATED" if total_rejected == 0 else "PARTIAL",
                        report.data_quality_score,
                        bar.source_reference,
                        now_utc,
                    ),
                )

    return ImportSummary(
        inserted_or_updated=len(report.valid_bars),
        rejected=total_rejected,
        data_quality_score=report.data_quality_score,
        issues=all_issues,
    )
