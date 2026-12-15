"""Dual market-data sync service (Yahoo Chart JSON + Google Finance Sheet CSV)."""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.calendar import IST
from iqts.data.providers.google_finance_csv import sync_google_finance_url
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.universe.security_master import list_instruments


@dataclass(frozen=True)
class SyncReport:
    yahoo_saved: int
    yahoo_failed: int
    google_finance_saved: int
    google_finance_rejected: int


def _yahoo_ticker(symbol: str, instrument_type: str, exchange: str = "NSE") -> str:
    if instrument_type == "INDEX" or symbol == "NIFTY50":
        return "^NSEI"
    if symbol.endswith((".NS", ".BO")):
        return symbol
    suffix = ".BO" if exchange.upper() == "BSE" else ".NS"
    return f"{symbol}{suffix}"


def _fetch_yahoo_chart(instrument_id: str, ticker: str, exchange: str, range_str: str = "1y") -> list[OHLCVBar]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(ticker)}?range={range_str}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp", [])
    quote = result["indicators"]["quote"][0]
    adj_list = result["indicators"].get("adjclose", [{}])
    adj = adj_list[0].get("adjclose") if adj_list else None

    bars: list[OHLCVBar] = []
    for i, ts_sec in enumerate(timestamps):
        o = quote["open"][i]
        h = quote["high"][i]
        l = quote["low"][i]
        raw_c = quote["close"][i]
        v = quote["volume"][i] or 0
        if None in (o, h, l, raw_c):
            continue

        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(raw_c)
        adj_status = "UNADJUSTED"
        if adj and i < len(adj) and adj[i] is not None and c_f > 0:
            adj_c = float(adj[i])
            factor = adj_c / c_f
            o_f = round(o_f * factor, 4)
            h_f = round(h_f * factor, 4)
            l_f = round(l_f * factor, 4)
            c_f = round(adj_c, 4)
            adj_status = "ADJUSTED"

        ist_date = datetime.fromtimestamp(ts_sec, tz=timezone.utc).astimezone(IST).date()
        norm_utc = datetime(ist_date.year, ist_date.month, ist_date.day, 15, 30, tzinfo=IST).astimezone(timezone.utc)
        bars.append(
            OHLCVBar(
                instrument_id=instrument_id,
                exchange=exchange.upper(),
                timeframe="1d",
                market_timestamp_utc=norm_utc,
                open=o_f,
                high=h_f,
                low=l_f,
                close=c_f,
                volume=float(v),
                adjustment_status=adj_status,
                provider="yahoo_chart_research",
                source_reference=ticker,
            )
        )
    return bars


def sync_all_market_data(
    db_path: Path,
    holidays: dict[str, str] | None = None,
    google_sheet_csv_url: str = "",
) -> SyncReport:
    yahoo_saved = 0
    yahoo_failed = 0
    now_utc = datetime.now(timezone.utc).isoformat()

    for inst in list_instruments(db_path, liquid_only=True):
        exch = inst.exchange_primary.upper()
        sym = (inst.bse_code if exch == "BSE" and inst.bse_code else inst.nse_symbol) or inst.instrument_id
        ticker = _yahoo_ticker(sym, inst.instrument_type, exchange=exch)
        try:
            bars = _fetch_yahoo_chart(inst.instrument_id, ticker, exch)
        except Exception:
            yahoo_failed += 1
            continue
        rep = validate_bars(bars, holidays=holidays)
        if rep.issues:
            log_data_quality_issues(db_path, "yahoo_chart_research", inst.instrument_id, rep.issues)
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
            yahoo_saved += len(rep.valid_bars)

    gf_saved, gf_rej = 0, 0
    if google_sheet_csv_url.strip():
        try:
            gf_saved, gf_rej = sync_google_finance_url(db_path, google_sheet_csv_url, holidays=holidays)
        except Exception:
            gf_rej += 1

    return SyncReport(
        yahoo_saved=yahoo_saved,
        yahoo_failed=yahoo_failed,
        google_finance_saved=gf_saved,
        google_finance_rejected=gf_rej,
    )
