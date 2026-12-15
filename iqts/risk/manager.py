"""Portfolio Risk Manager and Position Sizer for IQTS (Audited v1.1.0)."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection
from iqts.universe.security_master import resolve_symbol


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    quantity: int
    planned_value_inr: float
    planned_risk_inr: float
    open_positions_count: int
    max_correlation: float | None
    correlation_status: str = "NOT_APPLICABLE"  # NOT_APPLICABLE, PASS, FAIL, UNKNOWN
    rejection_reasons: list[str] = field(default_factory=list)
    estimated_cost_inr: float = 0.0
    total_effective_risk_inr: float = 0.0
    stressed_gap_risk_inr: float = 0.0


def _pearson_correlation(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 20:
        return None
    x = xs[-n:]
    y = ys[-n:]
    mx = sum(x) / n
    my = sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    den_x = math.sqrt(sum((a - mx) ** 2 for a in x))
    den_y = math.sqrt(sum((b - my) ** 2 for b in y))
    if den_x == 0 or den_y == 0:
        return None
    return num / (den_x * den_y)


def _daily_returns_map(db_path: Path, symbol: str, lookback: int = 60) -> dict[str, float]:
    inst = resolve_symbol(db_path, symbol)
    if not inst:
        return {}
    s = load_daily_series(db_path, inst.instrument_id, limit=lookback + 5, allow_demo=False)
    if not s or len(s.closes) < 21:
        return {}
    out: dict[str, float] = {}
    for i in range(1, len(s.closes)):
        if s.closes[i - 1] > 0:
            out[s.timestamps_utc[i][:10]] = (s.closes[i] / s.closes[i - 1]) - 1.0
    return out


def compute_max_pair_correlation(
    db_path: Path,
    candidate_symbol: str,
    open_symbols: list[str],
    lookback: int = 60,
) -> float | None:
    if not open_symbols:
        return None
    cand_rets = _daily_returns_map(db_path, candidate_symbol, lookback=lookback)
    if len(cand_rets) < 20:
        return None
    max_corr: float | None = None
    for sym in open_symbols:
        other_rets = _daily_returns_map(db_path, sym, lookback=lookback)
        common = sorted(set(cand_rets.keys()) & set(other_rets.keys()))
        if len(common) < 20:
            continue
        corr = _pearson_correlation(
            [cand_rets[d] for d in common],
            [other_rets[d] for d in common],
        )
        if corr is not None:
            max_corr = corr if max_corr is None else max(max_corr, corr)
    return round(max_corr, 3) if max_corr is not None else None


def evaluate_buy_risk_with_conn(
    conn: sqlite3.Connection,
    db_path: Path,
    risk_policy: dict[str, Any],
    symbol: str,
    entry_price: float,
    stop_loss: float,
    cash_available_inr: float,
    total_equity_inr: float,
    max_corr_threshold: float = 0.80,
    allow_unknown_correlation: bool = False,
) -> RiskDecision:
    """Evaluate buy risk using an active SQLite connection (for atomic transactions)."""
    cap = risk_policy.get("capital_policy", {})
    reserve = float(cap.get("cash_reserve_inr", 2000.0))
    max_pos = int(cap.get("max_positions", 2))
    max_alloc = float(cap.get("max_position_allocation_inr", 9000.0))
    risk_pct = float(cap.get("risk_per_trade_pct", 0.75)) / 100.0
    max_risk_trade = float(cap.get("max_risk_per_trade_inr", 150.0))
    agg_risk_pct = float(cap.get("aggregate_stop_risk_cap_pct", 1.5)) / 100.0
    max_agg_risk = float(cap.get("max_aggregate_stop_risk_inr", 300.0))

    reasons: list[str] = []
    if (
        not math.isfinite(entry_price)
        or not math.isfinite(stop_loss)
        or entry_price <= 0
        or stop_loss <= 0
        or stop_loss >= entry_price
    ):
        return RiskDecision(
            approved=False,
            quantity=0,
            planned_value_inr=0.0,
            planned_risk_inr=0.0,
            open_positions_count=0,
            max_correlation=None,
            correlation_status="NOT_APPLICABLE",
            rejection_reasons=["INVALID_ENTRY_OR_STOP"],
        )

    open_rows = conn.execute(
        "SELECT symbol, quantity, avg_entry_price, stop_loss FROM positions WHERE status = 'OPEN';"
    ).fetchall()

    open_syms = [str(r["symbol"]).upper() for r in open_rows]
    open_count = len(open_rows)
    open_stop_risk = sum(
        max(0.0, (float(r["avg_entry_price"]) - float(r["stop_loss"])) * int(r["quantity"]))
        for r in open_rows
    )

    if symbol.upper() in open_syms:
        reasons.append("DUPLICATE_OPEN_POSITION")
    if open_count >= max_pos:
        reasons.append("MAX_POSITIONS_REACHED")

    max_corr = compute_max_pair_correlation(db_path, symbol, open_syms)
    if not open_syms:
        corr_status = "NOT_APPLICABLE"
    elif max_corr is None:
        corr_status = "UNKNOWN"
        if not allow_unknown_correlation:
            reasons.append("UNKNOWN_CORRELATION")
    elif max_corr >= max_corr_threshold:
        corr_status = "FAIL"
        reasons.append(f"HIGH_CORRELATION_{max_corr:.2f}")
    else:
        corr_status = "PASS"

    stat_cfg = risk_policy.get("statutory_costs", {})
    dp_fee = float(stat_cfg.get("dp_sell_charge_inr", 15.93))
    cost_per_share = entry_price * 0.0035
    nominal_risk_per_share = entry_price - stop_loss
    include_costs = bool(cap.get("include_costs_in_sizing", False))

    allowed_trade_risk = min(total_equity_inr * risk_pct, max_risk_trade)
    allowed_agg_risk = min(total_equity_inr * agg_risk_pct, max_agg_risk)
    if include_costs:
        risk_per_share = nominal_risk_per_share + cost_per_share
        trade_budget = max(0.0, allowed_trade_risk - dp_fee)
        remaining_agg_risk = max(0.0, allowed_agg_risk - open_stop_risk - dp_fee)
    else:
        risk_per_share = nominal_risk_per_share
        trade_budget = allowed_trade_risk
        remaining_agg_risk = max(0.0, allowed_agg_risk - open_stop_risk)

    q_risk = math.floor(trade_budget / risk_per_share)
    q_agg = math.floor(remaining_agg_risk / risk_per_share)
    q_alloc = math.floor(max_alloc / entry_price)
    deployable_cash = max(0.0, cash_available_inr - reserve)
    q_cash = math.floor(deployable_cash / entry_price)

    qty = max(0, min(q_risk, q_agg, q_alloc, q_cash))
    if qty <= 0 and not reasons:
        if q_cash <= 0:
            reasons.append("INSUFFICIENT_DEPLOYABLE_CASH")
        elif q_agg <= 0:
            reasons.append("AGGREGATE_RISK_CAP_REACHED")
        else:
            reasons.append("POSITION_SIZE_ZERO")

    planned_val = round(qty * entry_price, 2)
    planned_risk = round(qty * nominal_risk_per_share, 2)
    est_cost = round((qty * cost_per_share) + (dp_fee if qty > 0 else 0.0), 2)
    eff_risk = round(planned_risk + est_cost, 2)
    stressed_gap_risk = round(planned_risk * 1.5 + est_cost, 2)

    return RiskDecision(
        approved=(len(reasons) == 0 and qty > 0),
        quantity=qty if not reasons else 0,
        planned_value_inr=planned_val if not reasons else 0.0,
        planned_risk_inr=planned_risk if not reasons else 0.0,
        open_positions_count=open_count,
        max_correlation=max_corr,
        correlation_status=corr_status,
        rejection_reasons=reasons,
        estimated_cost_inr=est_cost if not reasons else 0.0,
        total_effective_risk_inr=eff_risk if not reasons else 0.0,
        stressed_gap_risk_inr=stressed_gap_risk if not reasons else 0.0,
    )


def evaluate_buy_risk(
    db_path: Path,
    risk_policy: dict[str, Any],
    symbol: str,
    entry_price: float,
    stop_loss: float,
    cash_available_inr: float,
    total_equity_inr: float,
    max_corr_threshold: float = 0.80,
    allow_unknown_correlation: bool = False,
) -> RiskDecision:
    """Enforce position sizing, cash reserve, max positions, duplicate block, and correlation."""
    conn = get_connection(db_path)
    try:
        return evaluate_buy_risk_with_conn(
            conn=conn,
            db_path=db_path,
            risk_policy=risk_policy,
            symbol=symbol,
            entry_price=entry_price,
            stop_loss=stop_loss,
            cash_available_inr=cash_available_inr,
            total_equity_inr=total_equity_inr,
            max_corr_threshold=max_corr_threshold,
            allow_unknown_correlation=allow_unknown_correlation,
        )
    finally:
        conn.close()
