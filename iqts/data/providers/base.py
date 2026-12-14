"""Provider-independent market data interface."""

from __future__ import annotations

from typing import Protocol

from iqts.data.validator import OHLCVBar


class MarketDataProvider(Protocol):
    provider_name: str

    def fetch_daily_bars(
        self,
        instrument_id: str,
        symbol: str,
        exchange: str = "NSE",
    ) -> list[OHLCVBar]:
        """Return standardized OHLCVBar objects for validation and storage."""
        ...
