"""FY 2026-27 Indian equity delivery statutory charges calculator (Decimal / integer paise)."""

from __future__ import annotations

from dataclasses import dataclass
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


def _round_paise(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_delivery_charges(
    side: str,
    gross_value_paise: int,
    statutory_cfg: dict[str, Any] | None = None,
) -> ChargesBreakdown:
    """Compute Indian cash delivery charges in integer paise."""
    cfg = statutory_cfg or {}
    val = Decimal(gross_value_paise)
    side_u = side.upper()

    stt_pct = Decimal(str(cfg.get("delivery_stt_pct", 0.1))) / Decimal("100")
    nse_txn_pct = Decimal(str(cfg.get("nse_cash_txn_charge_pct", 0.00307))) / Decimal("100")
    sebi_pct = Decimal(str(cfg.get("sebi_turnover_fee_pct", 0.0001))) / Decimal("100")
    stamp_pct = Decimal(str(cfg.get("stamp_duty_buy_pct", 0.015))) / Decimal("100")
    gst_rate = Decimal(str(cfg.get("gst_pct", 18.0))) / Decimal("100")
    dp_sell_paise = _round_paise(Decimal(str(cfg.get("dp_sell_charge_inr", 15.93))) * Decimal("100"))

    stt = _round_paise(val * stt_pct)
    exch_txn = _round_paise(val * nse_txn_pct)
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
    )
