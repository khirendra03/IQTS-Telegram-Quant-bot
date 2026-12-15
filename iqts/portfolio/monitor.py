"""EOD Paper-Position Stop-Loss & Target Lifecycle Monitor (v1.0.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection
from iqts.execution.paper_broker import PaperExecutionResult, execute_paper_sell
from iqts.universe.security_master import resolve_symbol_with_exchange


def evaluate_open_paper_positions_eod(
    db_path: Path,
    risk_policy: dict[str, Any],
    allow_demo: bool = False,
) -> list[PaperExecutionResult]:
    """Check open paper positions against latest daily OHLC; conservative stop-first exit."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT symbol, exchange, quantity, stop_loss, target_price FROM positions WHERE status = 'OPEN';"
        ).fetchall()
    finally:
        conn.close()

    results: list[PaperExecutionResult] = []
    for r in rows:
        sym = str(r["symbol"])
        exch = str(r["exchange"] or "NSE").upper()
        sl = float(r["stop_loss"])
        tgt = float(r["target_price"])
        inst, _ = resolve_symbol_with_exchange(db_path, f"{exch}:{sym}")
        if not inst:
            continue
        series = load_daily_series(db_path, inst.instrument_id, allow_demo=allow_demo, exchange=exch)
        if not series or not series.closes:
            continue
        last_low = float(series.lows[-1])
        last_high = float(series.highs[-1])
        # Conservative ordering: stop-loss checked before target on same bar
        if last_low <= sl:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", sl, exit_reason="STOP_LOSS"
            )
            results.append(res)
        elif last_high >= tgt:
            res = execute_paper_sell(
                db_path, risk_policy, f"{exch}:{sym}", tgt, exit_reason="TARGET"
            )
            results.append(res)
    return results
