"""Date-aware Indian equity statutory & brokerage charges engine (Decimal / integer paise)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


@dataclass(frozen=True)
class ChargesBreakdown:
    total_paise: int
    stt_paise: int
    exchange_txn_paise: int
    sebi_paise: int
    stamp_duty_paise: int
    gst_paise: int
    dp_charge_paise: int
    brokerage_paise: int = 0


def _round_paise(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _historical_fee_rates(trade_date: date, exchange: str, product: str) -> dict[str, Decimal]:
    """Return statutory fee rates applicable on trade_date for NSE/BSE EQ."""
    exch = exchange.upper()
    prod = product.upper()

    if trade_date < date(2024, 10, 1):
        nse_txn = Decimal("0.00322")
        bse_txn = Decimal("0.00375")
    elif trade_date < date(2026, 4, 1):
        nse_txn = Decimal("0.00297")
        bse_txn = Decimal("0.00375")
    else:
        nse_txn = Decimal("0.00307")
        bse_txn = Decimal("0.00375")

    exch_txn_pct = nse_txn if exch == "NSE" else bse_txn
    stt_pct = Decimal("0.1") if prod == "DELIVERY" else Decimal("0.025")
    stamp_pct = Decimal("0.015") if prod == "DELIVERY" else Decimal("0.003")

    return {
        "stt_pct": stt_pct / Decimal("100"),
        "exch_txn_pct": exch_txn_pct / Decimal("100"),
        "sebi_pct": Decimal("0.0001") / Decimal("100"),
        "stamp_pct": stamp_pct / Decimal("100"),
        "gst_rate": Decimal("0.18"),
    }


def calculate_charges(
    trade_date: date,
    exchange: str = "NSE",
    segment: str = "EQ",
    product: str = "DELIVERY",
    side: str = "SELL",
    quantity: int = 1,
    price_paise: int = 0,
    broker_profile: str = "DISCOUNT_ZERO_BROKERAGE",
    dp_charge_paise: int | None = None,
) -> ChargesBreakdown:
    """Compute date-aware Indian statutory + brokerage charges in integer paise."""
    if quantity <= 0 or price_paise <= 0:
        return ChargesBreakdown(0, 0, 0, 0, 0, 0, 0, 0)
    if segment.upper() != "EQ":
        raise ValueError(f"Unsupported segment '{segment}' in v1.0.1 cash backtester.")

    gross_val = Decimal(quantity) * Decimal(price_paise)
    side_u = side.upper()
    prod_u = product.upper()
    rates = _historical_fee_rates(trade_date, exchange, prod_u)

    if prod_u == "DELIVERY":
        stt = _round_paise(gross_val * rates["stt_pct"])
    else:
        stt = _round_paise(gross_val * rates["stt_pct"]) if side_u == "SELL" else 0

    exch_txn = _round_paise(gross_val * rates["exch_txn_pct"])
    sebi = _round_paise(gross_val * rates["sebi_pct"])
    stamp = _round_paise(gross_val * rates["stamp_pct"]) if side_u == "BUY" else 0

    prof = broker_profile.upper()
    if prof == "DISCOUNT_ZERO_BROKERAGE" and prod_u == "DELIVERY":
        brokerage = 0
    elif prof == "FLAT_20_BROKERAGE":
        brokerage = min(2000, _round_paise(gross_val * Decimal("0.0003")))
    elif prof == "PERCENT_BROKERAGE":
        brokerage = _round_paise(gross_val * Decimal("0.001"))
    else:
        brokerage = 0

    if prod_u == "DELIVERY" and side_u == "SELL":
        dp_fee = 1593 if dp_charge_paise is None else max(0, int(dp_charge_paise))
    else:
        dp_fee = 0

    gst = _round_paise(Decimal(brokerage + exch_txn + sebi) * rates["gst_rate"])
    total = brokerage + stt + exch_txn + sebi + stamp + gst + dp_fee

    return ChargesBreakdown(
        total_paise=total,
        stt_paise=stt,
        exchange_txn_paise=exch_txn,
        sebi_paise=sebi,
        stamp_duty_paise=stamp,
        gst_paise=gst,
        dp_charge_paise=dp_fee,
        brokerage_paise=brokerage,
    )


def calculate_delivery_charges(
    side: str,
    gross_value_paise: int,
    statutory_cfg: dict[str, Any] | None = None,
    exchange: str = "NSE",
) -> ChargesBreakdown:
    """Compute FY 2026-27 Indian cash delivery charges in integer paise (NSE & BSE)."""
    cfg = statutory_cfg or {}
    val = Decimal(gross_value_paise)
    side_u = side.upper()
    exch_u = exchange.upper()

    stt_pct = Decimal(str(cfg.get("delivery_stt_pct", 0.1))) / Decimal("100")
    if exch_u == "BSE":
        txn_rate = Decimal(str(cfg.get("bse_cash_txn_charge_pct", 0.00375))) / Decimal("100")
    else:
        txn_rate = Decimal(str(cfg.get("nse_cash_txn_charge_pct", 0.00307))) / Decimal("100")
    sebi_pct = Decimal(str(cfg.get("sebi_turnover_fee_pct", 0.0001))) / Decimal("100")
    stamp_pct = Decimal(str(cfg.get("stamp_duty_buy_pct", 0.015))) / Decimal("100")
    gst_rate = Decimal(str(cfg.get("gst_pct", 18.0))) / Decimal("100")
    dp_sell_paise = _round_paise(Decimal(str(cfg.get("dp_sell_charge_inr", 15.93))) * Decimal("100"))

    stt = _round_paise(val * stt_pct)
    exch_txn = _round_paise(val * txn_rate)
    sebi = _round_paise(val * sebi_pct)
    stamp = _round_paise(val * stamp_pct) if side_u == "BUY" else 0
    dp_fee = dp_sell_paise if side_u == "SELL" else 0

    gst = _round_paise(Decimal(exch_txn + sebi) * gst_rate)
    total = stt + exch_txn + sebi + stamp + gst + dp_fee

    return ChargesBreakdown(
        total_paise=total,
        stt_paise=stt,
        exchange_txn_paise=exch_txn,
        sebi_paise=sebi,
        stamp_duty_paise=stamp,
        gst_paise=gst,
        dp_charge_paise=dp_fee,
        brokerage_paise=0,
    )
