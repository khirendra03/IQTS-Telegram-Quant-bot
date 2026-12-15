"""Atomic Paper Trading Broker using integer paise accounting (Audited v1.1.0)."""

from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from iqts.database.connection import transaction
from iqts.execution.charges import calculate_delivery_charges
from iqts.risk.manager import evaluate_buy_risk_with_conn
from iqts.universe.security_master import normalize_symbol_token, resolve_symbol_with_exchange


@dataclass(frozen=True)
class PaperExecutionResult:
    success: bool
    message: str
    order_id: str | None = None
    symbol: str = ""
    quantity: int = 0
    fill_price_inr: float = 0.0
    charges_inr: float = 0.0
    net_pnl_inr: float | None = None


def _to_paise(inr: float) -> int:
    return int((Decimal(str(inr)) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _to_inr(paise: int) -> float:
    return float((Decimal(paise) / Decimal("100")).quantize(Decimal("0.01")))


def _ensure_paper_account_conn(conn, risk_policy: dict[str, Any]) -> None:
    cap = risk_policy.get("capital_policy", {})
    start_p = _to_paise(float(cap.get("starting_capital_inr", 20000.0)))
    res_p = _to_paise(float(cap.get("cash_reserve_inr", 2000.0)))
    now_utc = datetime.now(timezone.utc).isoformat()
    row = conn.execute("SELECT 1 FROM paper_account WHERE account_id = 'CASH_SWING';").fetchone()
    if not row:
        conn.execute(
            """
            INSERT INTO paper_account (
                account_id, starting_capital_paise, cash_balance_paise,
                reserved_capital_paise, realized_pnl_paise, total_charges_paise, updated_at_utc
            ) VALUES (?, ?, ?, ?, 0, 0, ?);
            """,
            ("CASH_SWING", start_p, start_p, res_p, now_utc),
        )


def ensure_paper_account(db_path: Path, risk_policy: dict[str, Any]) -> None:
    with transaction(db_path, immediate=True) as conn:
        _ensure_paper_account_conn(conn, risk_policy)


def _compute_equity_paise(conn) -> tuple[int, int]:
    """Return (deployed_cost_paise, open_stop_risk_paise)."""
    rows = conn.execute(
        "SELECT quantity, avg_entry_price, stop_loss FROM positions WHERE status = 'OPEN';"
    ).fetchall()
    deployed = 0
    stop_risk = 0
    for r in rows:
        q = int(r["quantity"])
        e_p = _to_paise(float(r["avg_entry_price"]))
        s_p = _to_paise(float(r["stop_loss"]))
        deployed += q * e_p
        stop_risk += max(0, (e_p - s_p) * q)
    return deployed, stop_risk


def execute_paper_buy(
    db_path: Path,
    risk_policy: dict[str, Any],
    symbol: str,
    entry_price: float,
    stop_loss: float,
    target_price: float,
    strategy_id: str = "swing_breakout_v1",
    signal_id: str | None = None,
    slippage_bps: float = 5.0,
    allow_unknown_correlation: bool = False,
) -> PaperExecutionResult:
    """Validate instrument & prices, check risk, and execute BUY atomically."""
    for name, val in (
        ("entry_price", entry_price),
        ("stop_loss", stop_loss),
        ("target_price", target_price),
        ("slippage_bps", slippage_bps),
    ):
        if not math.isfinite(val):
            return PaperExecutionResult(False, f"Non-finite {name}.", symbol=symbol)
    if entry_price <= 0 or stop_loss <= 0 or target_price <= 0 or slippage_bps < 0:
        return PaperExecutionResult(False, "Prices must be positive and slippage non-negative.", symbol=symbol)
    if not (target_price > entry_price > stop_loss):
        return PaperExecutionResult(
            False,
            "Invalid long setup: must satisfy target_price > entry_price > stop_loss.",
            symbol=symbol,
        )

    inst, target_exchange = resolve_symbol_with_exchange(db_path, symbol)
    if not inst:
        return PaperExecutionResult(False, f"Unknown symbol '{symbol}' in Security Master.", symbol=symbol)
    canonical_sym = inst.nse_symbol or inst.bse_code or symbol.upper()

    if inst.trading_status.upper() != "ACTIVE":
        return PaperExecutionResult(False, f"Instrument {canonical_sym} is not ACTIVE.", symbol=canonical_sym)
    if not inst.is_liquid_universe:
        return PaperExecutionResult(False, f"Instrument {canonical_sym} is outside liquid universe.", symbol=canonical_sym)
    if inst.instrument_type.upper() != "EQ":
        return PaperExecutionResult(
            False,
            f"Unsupported instrument type '{inst.instrument_type}' for cash paper equity.",
            symbol=canonical_sym,
        )
    target_exchange = (target_exchange or target_exchange or "NSE").upper()
    if target_exchange not in {"NSE", "BSE"}:
        return PaperExecutionResult(
            False,
            f"Unsupported exchange '{target_exchange}'.",
            symbol=canonical_sym,
        )

    fill_price = round(entry_price * (1.0 + slippage_bps / 10000.0), 2)
    if not (target_price > fill_price > stop_loss):
        return PaperExecutionResult(
            False,
            "Fill price after slippage violates target_price > fill_price > stop_loss.",
            symbol=canonical_sym,
        )

    order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
    fill_id = f"FIL-{uuid.uuid4().hex[:10].upper()}"
    pos_id = f"POS-{uuid.uuid4().hex[:10].upper()}"
    now_utc = datetime.now(timezone.utc).isoformat()

    with transaction(db_path, immediate=True) as conn:
        _ensure_paper_account_conn(conn, risk_policy)
        acct = conn.execute("SELECT * FROM paper_account WHERE account_id = 'CASH_SWING';").fetchone()
        cash_p = int(acct["cash_balance_paise"])
        deployed_p, _ = _compute_equity_paise(conn)

        total_equity_inr = _to_inr(cash_p + deployed_p)
        cash_inr = _to_inr(cash_p)

        decision = evaluate_buy_risk_with_conn(
            conn=conn,
            db_path=db_path,
            risk_policy=risk_policy,
            symbol=canonical_sym,
            entry_price=fill_price,
            stop_loss=stop_loss,
            cash_available_inr=cash_inr,
            total_equity_inr=total_equity_inr,
            allow_unknown_correlation=allow_unknown_correlation,
        )
        if not decision.approved:
            return PaperExecutionResult(
                False,
                f"Risk engine rejected {canonical_sym}: {', '.join(decision.rejection_reasons)}",
                symbol=canonical_sym,
            )

        qty = decision.quantity
        fill_p = _to_paise(fill_price)
        gross_p = qty * fill_p
        charges = calculate_delivery_charges("BUY", gross_p, risk_policy.get("statutory_costs"), exchange=target_exchange)
        reserve_p = _to_paise(float(risk_policy.get("capital_policy", {}).get("cash_reserve_inr", 2000.0)))

        while qty > 0 and (cash_p - gross_p - charges.total_paise) < reserve_p:
            qty -= 1
            gross_p = qty * fill_p
            charges = calculate_delivery_charges("BUY", gross_p, risk_policy.get("statutory_costs"), exchange=target_exchange)

        if qty <= 0:
            return PaperExecutionResult(
                False,
                "Insufficient cash after statutory charges and reserve.",
                symbol=canonical_sym,
            )

        conn.execute(
            """
            INSERT INTO strategies (strategy_id, name, version, engine_type, eligibility, config_json, updated_at_utc)
            VALUES (?, ?, '1.1.0', 'SWING', 'PAPER_ELIGIBLE', '{}', ?)
            ON CONFLICT(strategy_id) DO NOTHING;
            """,
            (strategy_id, strategy_id, now_utc),
        )
        conn.execute(
            """
            INSERT INTO paper_orders (order_id, signal_id, symbol, exchange, side, order_type, quantity, limit_price, status, created_at_utc)
            VALUES (?, ?, ?, ?, 'BUY', 'MARKET', ?, ?, 'FILLED', ?);
            """,
            (order_id, signal_id, canonical_sym, target_exchange, qty, fill_price, now_utc),
        )
        conn.execute(
            """
            INSERT INTO paper_fills (fill_id, order_id, symbol, exchange, side, quantity, fill_price_paise, gross_value_paise, charges_paise, charges_breakdown_json, filled_at_utc)
            VALUES (?, ?, ?, ?, 'BUY', ?, ?, ?, ?, ?, ?);
            """,
            (
                fill_id, order_id, canonical_sym, target_exchange, qty, fill_p,
                gross_p, charges.total_paise, json.dumps(charges.__dict__), now_utc,
            ),
        )
        conn.execute(
            """
            INSERT INTO positions (
                position_id, symbol, exchange, strategy_id, quantity, avg_entry_price,
                stop_loss, target_price, status, opened_at_utc,
                entry_charges_paise, remaining_entry_charges_paise
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?);
            """,
            (
                pos_id, canonical_sym, target_exchange, strategy_id, qty, fill_price,
                stop_loss, target_price, now_utc, charges.total_paise, charges.total_paise,
            ),
        )
        new_cash = cash_p - gross_p - charges.total_paise
        conn.execute(
            """
            UPDATE paper_account
            SET cash_balance_paise = ?, total_charges_paise = total_charges_paise + ?, updated_at_utc = ?
            WHERE account_id = 'CASH_SWING';
            """,
            (new_cash, charges.total_paise, now_utc),
        )

    return PaperExecutionResult(
        success=True,
        message=f"Paper BUY filled: {qty} {canonical_sym} @ INR {fill_price:.2f} (Charges: INR {_to_inr(charges.total_paise):.2f})",
        order_id=order_id,
        symbol=canonical_sym,
        quantity=qty,
        fill_price_inr=fill_price,
        charges_inr=_to_inr(charges.total_paise),
    )


def execute_paper_sell(
    db_path: Path,
    risk_policy: dict[str, Any],
    symbol: str,
    exit_price: float,
    quantity: int | None = None,
    exit_reason: str = "MANUAL_EXIT",
    slippage_bps: float = 5.0,
) -> PaperExecutionResult:
    """Execute full or partial paper sell atomically, allocating original entry charges."""
    if not math.isfinite(exit_price) or exit_price <= 0:
        return PaperExecutionResult(False, "Exit price must be finite and positive.", symbol=symbol)
    if not math.isfinite(slippage_bps) or slippage_bps < 0:
        return PaperExecutionResult(False, "Slippage must be finite and non-negative.", symbol=symbol)

    clean_tok, explicit_exch = normalize_symbol_token(symbol)
    inst_sell, resolved_exch = resolve_symbol_with_exchange(db_path, symbol)
    if explicit_exch and not inst_sell:
        return PaperExecutionResult(
            False,
            f"Unknown symbol '{symbol}' on exchange {explicit_exch}.",
            symbol=clean_tok,
        )
    canonical_sym = (inst_sell.nse_symbol or inst_sell.bse_code) if inst_sell else clean_tok
    target_exch = explicit_exch or resolved_exch
    order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
    fill_id = f"FIL-{uuid.uuid4().hex[:10].upper()}"
    trade_id = f"TRD-{uuid.uuid4().hex[:10].upper()}"
    now_utc = datetime.now(timezone.utc).isoformat()

    with transaction(db_path, immediate=True) as conn:
        _ensure_paper_account_conn(conn, risk_policy)
        if explicit_exch and target_exch:
            pos = conn.execute(
                "SELECT * FROM positions WHERE UPPER(symbol) = ? AND UPPER(exchange) = ? AND status = 'OPEN' LIMIT 1;",
                (canonical_sym.upper(), target_exch.upper()),
            ).fetchone()
        else:
            pos = conn.execute(
                "SELECT * FROM positions WHERE UPPER(symbol) = ? AND status = 'OPEN' LIMIT 1;",
                (canonical_sym.upper(),),
            ).fetchone()
        if not pos:
            msg_exch = f" ({target_exch})" if explicit_exch else ""
            return PaperExecutionResult(False, f"No open paper position for {canonical_sym}{msg_exch}.", symbol=canonical_sym)

        held_qty = int(pos["quantity"])
        sell_qty = held_qty if quantity is None else int(quantity)
        if sell_qty <= 0 or sell_qty > held_qty:
            return PaperExecutionResult(False, f"Invalid sell quantity {sell_qty} (held: {held_qty}).", symbol=canonical_sym)

        fill_price = round(exit_price * (1.0 - slippage_bps / 10000.0), 2)
        if fill_price <= 0:
            return PaperExecutionResult(False, "Fill price after slippage must be positive.", symbol=canonical_sym)
        fill_p = _to_paise(fill_price)
        entry_p = _to_paise(float(pos["avg_entry_price"]))
        stop_p = _to_paise(float(pos["stop_loss"]))
        gross_sell_p = sell_qty * fill_p

        min_exit_inr = float(risk_policy.get("eligibility_gates", {}).get("min_economic_exit_value_inr", 2500.0))
        if sell_qty < held_qty and _to_inr(gross_sell_p) < min_exit_inr:
            return PaperExecutionResult(
                False,
                f"Partial exit value INR {_to_inr(gross_sell_p):.2f} is below minimum economic threshold INR {min_exit_inr:.0f} (DP fee drag).",
                symbol=canonical_sym,
            )

        sell_charges = calculate_delivery_charges("SELL", gross_sell_p, risk_policy.get("statutory_costs"), exchange=str(pos["exchange"] or "NSE"))
        rem_entry_charges_p = int(pos["remaining_entry_charges_paise"] or 0)
        if sell_qty == held_qty:
            alloc_entry_charges_p = rem_entry_charges_p
        else:
            alloc_entry_charges_p = (rem_entry_charges_p * sell_qty) // held_qty
        new_rem_entry_charges_p = rem_entry_charges_p - alloc_entry_charges_p

        total_round_trip_charges_p = alloc_entry_charges_p + sell_charges.total_paise
        gross_pnl_p = (fill_p - entry_p) * sell_qty
        net_pnl_p = gross_pnl_p - total_round_trip_charges_p
        risk_per_share_p = max(1, entry_p - stop_p)
        r_mult = round((fill_p - entry_p) / risk_per_share_p, 2)
        remaining_qty = held_qty - sell_qty

        conn.execute(
            """
            INSERT INTO paper_orders (order_id, signal_id, symbol, exchange, side, order_type, quantity, limit_price, status, created_at_utc)
            VALUES (?, NULL, ?, ?, 'SELL', 'MARKET', ?, ?, 'FILLED', ?);
            """,
            (order_id, canonical_sym, pos["exchange"], sell_qty, fill_price, now_utc),
        )
        conn.execute(
            """
            INSERT INTO paper_fills (fill_id, order_id, symbol, exchange, side, quantity, fill_price_paise, gross_value_paise, charges_paise, charges_breakdown_json, filled_at_utc)
            VALUES (?, ?, ?, ?, 'SELL', ?, ?, ?, ?, ?, ?);
            """,
            (
                fill_id, order_id, canonical_sym, pos["exchange"], sell_qty, fill_p,
                gross_sell_p, sell_charges.total_paise, json.dumps(sell_charges.__dict__), now_utc,
            ),
        )
        conn.execute(
            """
            INSERT INTO trade_history (
                trade_id, position_id, symbol, exchange, strategy_id, quantity,
                entry_price_paise, exit_price_paise, gross_pnl_paise, charges_paise,
                entry_charges_paise, exit_charges_paise,
                net_pnl_paise, r_multiple, exit_reason, opened_at_utc, closed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                trade_id, pos["position_id"], canonical_sym, pos["exchange"], pos["strategy_id"],
                sell_qty, entry_p, fill_p, gross_pnl_p, total_round_trip_charges_p,
                alloc_entry_charges_p, sell_charges.total_paise,
                net_pnl_p, r_mult, exit_reason, pos["opened_at_utc"], now_utc,
            ),
        )
        if remaining_qty == 0:
            conn.execute(
                """
                UPDATE positions
                SET quantity = 0, remaining_entry_charges_paise = 0, status = 'CLOSED', closed_at_utc = ?
                WHERE position_id = ?;
                """,
                (now_utc, pos["position_id"]),
            )
        else:
            conn.execute(
                """
                UPDATE positions
                SET quantity = ?, remaining_entry_charges_paise = ?
                WHERE position_id = ?;
                """,
                (remaining_qty, new_rem_entry_charges_p, pos["position_id"]),
            )
        conn.execute(
            """
            UPDATE paper_account
            SET cash_balance_paise = cash_balance_paise + ? - ?,
                realized_pnl_paise = realized_pnl_paise + ?,
                total_charges_paise = total_charges_paise + ?,
                updated_at_utc = ?
            WHERE account_id = 'CASH_SWING';
            """,
            (gross_sell_p, sell_charges.total_paise, net_pnl_p, sell_charges.total_paise, now_utc),
        )

    return PaperExecutionResult(
        success=True,
        message=(
            f"Paper SELL filled: {sell_qty} {canonical_sym} @ INR {fill_price:.2f} | "
            f"Net P&L: INR {_to_inr(net_pnl_p):+.2f} ({r_mult:+.2f}R)"
        ),
        order_id=order_id,
        symbol=canonical_sym,
        quantity=sell_qty,
        fill_price_inr=fill_price,
        charges_inr=_to_inr(sell_charges.total_paise),
        net_pnl_inr=_to_inr(net_pnl_p),
    )
