"""Portfolio Equity Snapshots & CSV Export Utilities (v1.0.0)."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iqts.database.connection import get_connection, transaction
from iqts.portfolio.ledger import get_portfolio_summary, get_recent_journal


def record_equity_snapshot(db_path: Path, risk_policy: dict[str, Any]) -> None:
    """Persist a point-in-time portfolio equity snapshot to equity_snapshots."""
    p = get_portfolio_summary(db_path, risk_policy)
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO portfolio_snapshots (
                cash_balance_inr, deployed_capital_inr, reserved_capital_inr,
                unrealized_pnl_inr, realized_pnl_inr, total_equity_inr, snapshot_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (
                p.cash_balance,
                p.deployed_capital,
                p.reserved_capital,
                p.unrealized_pnl,
                p.realized_pnl,
                p.total_equity,
                now_utc,
            ),
        )


def export_journal_csv_bytes(db_path: Path, limit: int = 500) -> bytes:
    """Export closed paper trade journal to UTF-8 CSV bytes."""
    trades = get_recent_journal(db_path, limit=limit)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "trade_id", "symbol", "exchange", "quantity", "entry_price_inr",
        "exit_price_inr", "gross_pnl_inr", "charges_inr", "net_pnl_inr",
        "r_multiple", "exit_reason", "opened_at_utc", "closed_at_utc",
    ])
    for t in trades:
        writer.writerow([
            t.get("trade_id", ""),
            t.get("symbol", ""),
            t.get("exchange", ""),
            t.get("quantity", 0),
            round(float(t.get("entry_price_paise", 0)) / 100.0, 2),
            round(float(t.get("exit_price_paise", 0)) / 100.0, 2),
            round(float(t.get("gross_pnl_paise", 0)) / 100.0, 2),
            round(float(t.get("charges_paise", 0)) / 100.0, 2),
            round(float(t.get("net_pnl_paise", 0)) / 100.0, 2),
            t.get("r_multiple", 0.0),
            t.get("exit_reason", ""),
            t.get("opened_at_utc", ""),
            t.get("closed_at_utc", ""),
        ])
    return buf.getvalue().encode("utf-8")
