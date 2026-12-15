"""EOD Paper-Position Stop-Loss & Target Lifecycle Monitor (v1.1.0)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from iqts.data.calendar import IST
from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection
from iqts.execution.paper_broker import PaperExecutionResult, execute_paper_sell
from iqts.universe.security_master import resolve_symbol_with_exchange


def _to_ist_date_str(ts_str: str) -> str:
    try:
        dt = datetime.fromisoformat(ts_str)
        if dt.tzinfo is not None:
            return dt.astimezone(IST).date().isoformat()
        return dt.date().isoformat()
    except Exception:
        return str(ts_str)[:10]


def evaluate_open_paper_positions_eod(
    db_path: Path,
    risk_policy: dict[str, Any],
    allow_demo: bool = False,
    target_date: str | None = None,
) -> list[PaperExecutionResult]:
    """Check open paper positions against daily OHLC; gap-aware, date-ordered, stop-first exit."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT symbol, exchange, quantity, stop_loss, target_price, opened_at_utc FROM positions WHERE status = 'OPEN';"
        ).fetchall()
    finally:
        conn.close()

    results: list[PaperExecutionResult] = []
    for r in rows:
        sym = str(r["symbol"])
        exch = str(r["exchange"] or "NSE").upper()
        sl = float(r["stop_loss"])
        tgt = float(r["target_price"])
        opened_date = str(r["opened_at_utc"] or "")[:10]

        inst, _ = resolve_symbol_with_exchange(db_path, f"{exch}:{sym}")
        if not inst:
            continue
        series = load_daily_series(db_path, inst.instrument_id, allow_demo=allow_demo, exchange=exch)
        if not series or not series.closes:
            continue

        bar_idx = -1
        if target_date is not None:
            matched_idx = None
            for i, ts in enumerate(series.timestamps_utc):
                if _to_ist_date_str(ts) == target_date:
                    matched_idx = i
            if matched_idx is None:
                continue
            bar_idx = matched_idx

        bar_date = str(series.timestamps_utc[bar_idx])[:10]
        if opened_date and bar_date < opened_date:
            continue

        bar_open = float(series.opens[bar_idx])
        bar_low = float(series.lows[bar_idx])
        bar_high = float(series.highs[bar_idx])

        # Conservative ordering with gap-aware fill pricing
        if bar_open <= sl:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", bar_open, exit_reason="STOP_LOSS"
            )
            results.append(res)
        elif bar_low <= sl:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", sl, exit_reason="STOP_LOSS"
            )
            results.append(res)
        elif bar_open >= tgt:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", bar_open, exit_reason="TARGET"
            )
            results.append(res)
        elif bar_high >= tgt:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", tgt, exit_reason="TARGET"
            )
            results.append(res)
    return results
