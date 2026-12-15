"""Conservative T+1 open fill model with gap, circuit-limit, liquidity, and ambiguous-bar handling."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


@dataclass(frozen=True)
class FillSimulation:
    filled: bool
    fill_price_paise: int
    reason: str
    ambiguous: bool = False


def _to_paise(val: float) -> int:
    return int((Decimal(str(val)) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def apply_slippage_paise(price_paise: int, side: str, slippage_bps: float) -> int:
    mult = Decimal("1") + (Decimal(str(slippage_bps)) / Decimal("10000")) * (
        Decimal("1") if side.upper() == "BUY" else Decimal("-1")
    )
    return max(1, int((Decimal(price_paise) * mult).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def simulate_next_open_entry(
    bar_open: float,
    bar_volume: float,
    prev_close: float,
    planned_entry: float,
    slippage_bps: float = 5.0,
    max_entry_gap_pct: float = 3.0,
    circuit_limit_pct: float = 19.5,
) -> FillSimulation:
    """Simulate T+1 open entry with gap, circuit-limit, and zero-volume guards."""
    if bar_volume <= 0 or bar_open <= 0 or prev_close <= 0:
        return FillSimulation(False, 0, "NO_LIQUIDITY_OR_BAD_BAR")

    gap_from_prev_pct = abs((bar_open - prev_close) / prev_close) * 100.0
    if gap_from_prev_pct >= circuit_limit_pct:
        return FillSimulation(False, 0, "CIRCUIT_LIMIT_GAP")

    gap_above_entry_pct = ((bar_open - planned_entry) / planned_entry) * 100.0
    if gap_above_entry_pct > max_entry_gap_pct:
        return FillSimulation(False, 0, f"ENTRY_GAP_TOO_HIGH_{gap_above_entry_pct:.2f}PCT")

    fill_p = apply_slippage_paise(_to_paise(bar_open), "BUY", slippage_bps)
    return FillSimulation(True, fill_p, "T1_OPEN_FILLED")


def simulate_exit_on_bar(
    bar_open: float,
    bar_high: float,
    bar_low: float,
    bar_volume: float,
    stop_loss_paise: int,
    target_paise: int,
    slippage_bps: float = 5.0,
) -> FillSimulation | None:
    """Conservatively evaluate stop/target exit on a daily bar.

    - Gap down through stop -> exits at bar_open (worse than stop).
    - Gap up through target -> exits at bar_open.
    - Both stop and target hit inside same daily bar -> conservatively assumes STOP_LOSS hit first (ambiguous=True).
    """
    if bar_volume <= 0 or bar_open <= 0:
        return None

    open_p = _to_paise(bar_open)
    high_p = _to_paise(bar_high)
    low_p = _to_paise(bar_low)

    if open_p <= stop_loss_paise:
        return FillSimulation(True, apply_slippage_paise(open_p, "SELL", slippage_bps), "GAP_STOP_LOSS")
    if open_p >= target_paise:
        return FillSimulation(True, apply_slippage_paise(open_p, "SELL", slippage_bps), "GAP_TARGET")

    hit_stop = low_p <= stop_loss_paise
    hit_target = high_p >= target_paise

    if hit_stop and hit_target:
        return FillSimulation(
            True,
            apply_slippage_paise(stop_loss_paise, "SELL", slippage_bps),
            "AMBIGUOUS_BAR_CONSERVATIVE_STOP",
            ambiguous=True,
        )
    if hit_stop:
        return FillSimulation(True, apply_slippage_paise(stop_loss_paise, "SELL", slippage_bps), "STOP_LOSS")
    if hit_target:
        return FillSimulation(True, apply_slippage_paise(target_paise, "SELL", slippage_bps), "TARGET_HIT")
    return None
