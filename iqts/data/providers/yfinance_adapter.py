"""Optional yfinance research adapter (never treated as exchange-grade production feed)."""

from __future__ import annotations

from datetime import datetime, timezone

from iqts.data.validator import OHLCVBar


class YFinanceResearchAdapter:
    provider_name = "yfinance_research"

    def fetch_daily_bars(
        self,
        instrument_id: str,
        symbol: str,
        exchange: str = "NSE",
        period: str = "1y",
    ) -> list[OHLCVBar]:
        try:
            import yfinance as yf  # type: ignore
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("yfinance is not installed. Install it only for optional research.") from exc

        suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
        ticker_sym = symbol if symbol.endswith((".NS", ".BO")) else f"{symbol}{suffix}"
        df = yf.Ticker(ticker_sym).history(period=period, interval="1d", auto_adjust=True)
        if df is None or df.empty:
            return []

        bars: list[OHLCVBar] = []
        for idx, row in df.iterrows():
            ts = idx.to_pydatetime()
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            bars.append(
                OHLCVBar(
                    instrument_id=instrument_id,
                    exchange=exchange.upper(),
                    timeframe="1d",
                    market_timestamp_utc=ts.astimezone(timezone.utc),
                    open=float(row["Open"]),
                    high=float(row["High"]),
                    low=float(row["Low"]),
                    close=float(row["Close"]),
                    volume=float(row["Volume"]),
                    adjustment_status="ADJUSTED",
                    provider=self.provider_name,
                    source_reference=ticker_sym,
                )
            )
        return bars
