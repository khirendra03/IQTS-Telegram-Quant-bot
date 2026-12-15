"""Google Sheets (=GOOGLEFINANCE) CSV / published-URL importer."""

from __future__ import annotations

import csv
import io
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.calendar import IST
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.universe.security_master import resolve_symbol


def _parse_gf_timestamp(raw: str) -> datetime:
    val = raw.strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(val, fmt)
            if dt.hour == 0 and dt.minute == 0:
                dt = dt.replace(hour=15, minute=30)
            return dt.replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            continue
    dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc)


def import_google_finance_csv_text(
    db_path: Path,
    csv_text: str,
    default_symbol: str | None = None,
    holidays: dict[str, str] | None = None,
) -> tuple[int, int]:
    """Import rows from Google Sheets =GOOGLEFINANCE() CSV text. Returns (saved, rejected)."""
    reader = csv.DictReader(io.StringIO(csv_text))
    by_inst: dict[str, list[OHLCVBar]] = {}
    parse_errors = 0

    for row in reader:
        norm = {k.strip().lower(): (v.strip() if v is not None else "") for k, v in row.items() if k}
        sym = norm.get("symbol") or norm.get("ticker") or default_symbol or ""
        if sym.startswith(("NSE:", "BSE:")):
            exch, clean_sym = sym.split(":", 1)
        else:
            exch, clean_sym = "NSE", sym

        inst = resolve_symbol(db_path, clean_sym)
        if not inst:
            parse_errors += 1
            continue

        ts_raw = norm.get("date") or norm.get("timestamp") or ""
        try:
            ts_utc = _parse_gf_timestamp(ts_raw)
            bar = OHLCVBar(
                instrument_id=inst.instrument_id,
                exchange=exch.upper(),
                timeframe="1d",
                market_timestamp_utc=ts_utc,
                open=float(norm["open"]),
                high=float(norm["high"]),
                low=float(norm["low"]),
                close=float(norm["close"]),
                volume=float(norm.get("volume", 0) or 0),
                adjustment_status="ADJUSTED",
                provider="google_finance_sheet",
                source_reference="google_sheets_csv",
            )
            by_inst.setdefault(inst.instrument_id, []).append(bar)
        except Exception:
            parse_errors += 1

    saved = 0
    rejected = parse_errors
    now_utc = datetime.now(timezone.utc).isoformat()

    for inst_id, bars in by_inst.items():
        rep = validate_bars(bars, holidays=holidays)
        rejected += rep.rejected_count
        if rep.issues:
            log_data_quality_issues(db_path, "google_finance_sheet", inst_id, rep.issues)
        if rep.valid_bars:
            with transaction(db_path) as conn:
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
                        DO UPDATE SET
                            open = excluded.open, high = excluded.high, low = excluded.low,
                            close = excluded.close, volume = excluded.volume,
                            provider = excluded.provider, data_quality_score = excluded.data_quality_score,
                            retrieved_at_utc = excluded.retrieved_at_utc;
                        """,
                        (
                            b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                            b.open, b.high, b.low, b.close, b.volume, b.currency,
                            b.adjustment_status, b.provider, "VALIDATED", rep.data_quality_score,
                            b.source_reference, now_utc,
                        ),
                    )
            saved += len(rep.valid_bars)
    return saved, rejected


def sync_google_finance_url(
    db_path: Path,
    csv_url: str,
    holidays: dict[str, str] | None = None,
) -> tuple[int, int]:
    req = urllib.request.Request(csv_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        text = resp.read().decode("utf-8-sig")
    return import_google_finance_csv_text(db_path, text, holidays=holidays)
