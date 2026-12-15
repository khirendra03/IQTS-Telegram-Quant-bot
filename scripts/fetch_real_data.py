"""Fetch real NSE daily OHLCV bars into IQTS SQLite using yfinance or pure-Python fallback."""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import load_config
from iqts.data.calendar import IST
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.database.migrations import run_migrations
from iqts.universe.security_master import list_instruments, seed_universe_from_config


def _yahoo_ticker(symbol: str, instrument_type: str) -> str:
    if instrument_type == "INDEX" or symbol == "NIFTY50":
        return "^NSEI"
    if symbol.endswith((".NS", ".BO")):
        return symbol
    return f"{symbol}.NS"


def fetch_via_urllib(instrument_id: str, ticker: str, exchange: str, range_str: str = "1y") -> list[OHLCVBar]:
    """Zero-dependency Yahoo chart JSON fetcher (works on Termux Python 3.14 without pandas)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(ticker)}?range={range_str}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp", [])
    quote = result["indicators"]["quote"][0]
    adj = result["indicators"].get("adjclose", [{}])[0].get("adjclose")

    bars: list[OHLCVBar] = []
    for i, ts_sec in enumerate(timestamps):
        o = quote["open"][i]
        h = quote["high"][i]
        l = quote["low"][i]
        c = adj[i] if (adj and i < len(adj) and adj[i] is not None) else quote["close"][i]
        v = quote["volume"][i] or 0
        if None in (o, h, l, c):
            continue
        dt_utc = datetime.fromtimestamp(ts_sec, tz=timezone.utc)
        # Normalize EOD bar to 15:30 IST -> UTC for consistency
        ist_date = dt_utc.astimezone(IST).date()
        norm_utc = datetime(ist_date.year, ist_date.month, ist_date.day, 15, 30, tzinfo=IST).astimezone(timezone.utc)
        bars.append(
            OHLCVBar(
                instrument_id=instrument_id,
                exchange=exchange,
                timeframe="1d",
                market_timestamp_utc=norm_utc,
                open=float(o),
                high=float(h),
                low=float(l),
                close=float(c),
                volume=float(v),
                adjustment_status="ADJUSTED",
                provider="yahoo_chart_research",
                source_reference=ticker,
            )
        )
    return bars


def main() -> None:
    cfg = load_config(require_token=False)
    run_migrations(cfg.db_path)
    seed_universe_from_config(cfg.db_path, cfg.seed_universe)
    now_utc = datetime.now(timezone.utc).isoformat()

    total_saved = 0
    for inst in list_instruments(cfg.db_path, liquid_only=True):
        sym = inst.nse_symbol or inst.instrument_id
        ticker = _yahoo_ticker(sym, inst.instrument_type)
        try:
            bars = fetch_via_urllib(inst.instrument_id, ticker, inst.exchange_primary, range_str="1y")
        except Exception as exc:
            print(f"[!] Failed {sym} ({ticker}): {exc}")
            continue

        rep = validate_bars(bars, holidays=cfg.holidays)
        if rep.issues:
            log_data_quality_issues(cfg.db_path, "yahoo_chart_research", inst.instrument_id, rep.issues)

        with transaction(cfg.db_path) as conn:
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
                        open = excluded.open,
                        high = excluded.high,
                        low = excluded.low,
                        close = excluded.close,
                        volume = excluded.volume,
                        provider = excluded.provider,
                        data_quality_status = excluded.data_quality_status,
                        data_quality_score = excluded.data_quality_score,
                        retrieved_at_utc = excluded.retrieved_at_utc;
                    """,
                    (
                        b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                        b.open, b.high, b.low, b.close, b.volume, b.currency,
                        b.adjustment_status, b.provider, "VALIDATED", rep.data_quality_score,
                        b.source_reference, now_utc,
                    ),
                )
        total_saved += len(rep.valid_bars)
        print(f"[+] {sym} ({ticker}): saved {len(rep.valid_bars)} bars (DQ: {rep.data_quality_score}/100)")

    print(f"Done. Total validated bars saved: {total_saved}")


if __name__ == "__main__":
    main()
