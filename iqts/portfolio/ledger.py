"""Portfolio summary, open positions, and trade journal queries."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from iqts.database.connection import get_connection
from iqts.execution.paper_broker import ensure_paper_account
from iqts.universe.security_master import resolve_symbol


@dataclass(frozen=True)
class OpenPositionView:
    symbol: str
    quantity: int
    entry_price: float
    last_price: float
    stop_loss: float
    target_price: float
    unrealized_pnl: float
    open_risk: float


@dataclass(frozen=True)
class PortfolioSummary:
    starting_capital: float
    cash_balance: float
    reserved_capital: float
    deployed_capital: float
    unrealized_pnl: float
    realized_pnl: float
    total_charges: float
    total_equity: float
    open_stop_risk: float
    positions: list[OpenPositionView]


def _paise_to_inr(p: int) -> float:
    return float((Decimal(p) / Decimal("100")).quantize(Decimal("0.01")))


def get_portfolio_summary(db_path: Path, risk_policy: dict[str, Any]) -> PortfolioSummary:
    ensure_paper_account(db_path, risk_policy)
    conn = get_connection(db_path)
    try:
        acct = conn.execute("SELECT * FROM paper_account WHERE account_id = 'CASH_SWING';").fetchone()
        pos_rows = conn.execute("SELECT * FROM positions WHERE status = 'OPEN' ORDER BY opened_at_utc ASC;").fetchall()
    finally:
        conn.close()

    views: list[OpenPositionView] = []
    deployed = 0.0
    unrealized = 0.0
    open_risk = 0.0

    for r in pos_rows:
        sym = str(r["symbol"])
        qty = int(r["quantity"])
        entry = float(r["avg_entry_price"])
        stop = float(r["stop_loss"])
        target = float(r["target_price"])

        last_px = entry
        inst = resolve_symbol(db_path, sym)
        if inst:
            c2 = get_connection(db_path)
            try:
                bar = c2.execute(
                    """
                    SELECT close FROM market_bars
                    WHERE instrument_id = ? AND timeframe = '1d' AND provider != 'synthetic_demo'
                    ORDER BY market_timestamp_utc DESC LIMIT 1;
                    """,
                    (inst.instrument_id,),
                ).fetchone()
                if bar:
                    last_px = float(bar["close"])
            finally:
                c2.close()

        u_pnl = round((last_px - entry) * qty, 2)
        pos_risk = round(max(0.0, (entry - stop) * qty), 2)
        deployed += round(entry * qty, 2)
        unrealized += u_pnl
        open_risk += pos_risk
        views.append(
            OpenPositionView(
                symbol=sym,
                quantity=qty,
                entry_price=entry,
                last_price=last_px,
                stop_loss=stop,
                target_price=target,
                unrealized_pnl=u_pnl,
                open_risk=pos_risk,
            )
        )

    cash = _paise_to_inr(int(acct["cash_balance_paise"]))
    start_cap = _paise_to_inr(int(acct["starting_capital_paise"]))
    reserved = _paise_to_inr(int(acct["reserved_capital_paise"]))
    realized = _paise_to_inr(int(acct["realized_pnl_paise"]))
    charges = _paise_to_inr(int(acct["total_charges_paise"]))
    equity = round(cash + deployed + unrealized, 2)

    return PortfolioSummary(
        starting_capital=start_cap,
        cash_balance=cash,
        reserved_capital=reserved,
        deployed_capital=round(deployed, 2),
        unrealized_pnl=round(unrealized, 2),
        realized_pnl=realized,
        total_charges=charges,
        total_equity=equity,
        open_stop_risk=round(open_risk, 2),
        positions=views,
    )


def get_recent_journal(db_path: Path, limit: int = 10) -> list[dict[str, Any]]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM trade_history ORDER BY closed_at_utc DESC LIMIT ?;",
            (int(limit),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]
