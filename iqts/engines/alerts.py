"""Watchlist & Price Alert Engine (v1.0.0)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection, transaction
from iqts.universe.security_master import resolve_symbol


@dataclass(frozen=True)
class WatchlistEntry:
    symbol: str
    note: str
    last_close: float | None
    added_at_utc: str


@dataclass(frozen=True)
class PriceAlert:
    alert_id: str
    symbol: str
    condition: str  # ABOVE or BELOW
    target_price: float
    status: str
    created_at_utc: str
    triggered_at_utc: str | None = None
    last_close: float | None = None


def add_watch(db_path: Path, symbol: str, note: str = "") -> tuple[bool, str]:
    sym = symbol.strip().upper()
    if not sym:
        return False, "Symbol is required."
    inst = resolve_symbol(db_path, sym)
    canon = (inst.nse_symbol or inst.instrument_id) if inst else sym
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO watchlist (symbol, note, added_at_utc)
            VALUES (?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET note = excluded.note;
            """,
            (canon, note.strip(), now_utc),
        )
    return True, f"Added {canon} to watchlist."


def remove_watch(db_path: Path, symbol: str) -> tuple[bool, str]:
    sym = symbol.strip().upper()
    with transaction(db_path) as conn:
        cur = conn.execute("DELETE FROM watchlist WHERE UPPER(symbol) = ?;", (sym,))
    if cur.rowcount == 0:
        return False, f"{sym} is not in your watchlist."
    return True, f"Removed {sym} from watchlist."


def list_watchlist(db_path: Path, allow_demo: bool = False) -> list[WatchlistEntry]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT symbol, note, added_at_utc FROM watchlist ORDER BY added_at_utc DESC;").fetchall()
    finally:
        conn.close()
    out: list[WatchlistEntry] = []
    for r in rows:
        sym = str(r["symbol"])
        inst = resolve_symbol(db_path, sym)
        last_close: float | None = None
        if inst:
            s = load_daily_series(db_path, inst.instrument_id, allow_demo=allow_demo)
            if s and s.closes:
                last_close = round(float(s.closes[-1]), 2)
        out.append(WatchlistEntry(sym, str(r["note"] or ""), last_close, str(r["added_at_utc"])))
    return out


def create_price_alert(db_path: Path, symbol: str, condition: str, target_price: float) -> tuple[bool, str]:
    sym = symbol.strip().upper()
    cond = condition.strip().upper()
    if cond not in {"ABOVE", "BELOW"}:
        return False, "Condition must be ABOVE or BELOW."
    if target_price <= 0:
        return False, "Target price must be positive."
    inst = resolve_symbol(db_path, sym)
    canon = (inst.nse_symbol or inst.instrument_id) if inst else sym
    aid = f"ALT-{uuid.uuid4().hex[:8].upper()}"
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO price_alerts (alert_id, symbol, condition, target_price, status, created_at_utc)
            VALUES (?, ?, ?, ?, 'ACTIVE', ?);
            """,
            (aid, canon, cond, round(float(target_price), 2), now_utc),
        )
    return True, f"Alert {aid} set: {canon} {cond} INR {target_price:.2f}"


def list_price_alerts(db_path: Path, active_only: bool = True) -> list[PriceAlert]:
    conn = get_connection(db_path)
    try:
        q = "SELECT * FROM price_alerts"
        if active_only:
            q += " WHERE status = 'ACTIVE'"
        q += " ORDER BY created_at_utc DESC;"
        rows = conn.execute(q).fetchall()
    finally:
        conn.close()
    return [
        PriceAlert(
            alert_id=str(r["alert_id"]),
            symbol=str(r["symbol"]),
            condition=str(r["condition"]),
            target_price=float(r["target_price"]),
            status=str(r["status"]),
            created_at_utc=str(r["created_at_utc"]),
            triggered_at_utc=str(r["triggered_at_utc"]) if r["triggered_at_utc"] else None,
        )
        for r in rows
    ]


def cancel_price_alert(db_path: Path, alert_id: str) -> tuple[bool, str]:
    aid = alert_id.strip().upper()
    with transaction(db_path) as conn:
        cur = conn.execute(
            "UPDATE price_alerts SET status = 'CANCELLED' WHERE UPPER(alert_id) = ? AND status = 'ACTIVE';",
            (aid,),
        )
    if cur.rowcount == 0:
        return False, f"Active alert '{aid}' not found."
    return True, f"Cancelled alert {aid}."


def evaluate_active_alerts(db_path: Path, allow_demo: bool = False) -> list[PriceAlert]:
    """Check active alerts against latest daily closes and mark triggered alerts."""
    active = list_price_alerts(db_path, active_only=True)
    if not active:
        return []
    triggered: list[PriceAlert] = []
    now_utc = datetime.now(timezone.utc).isoformat()
    for al in active:
        inst = resolve_symbol(db_path, al.symbol)
        if not inst:
            continue
        s = load_daily_series(db_path, inst.instrument_id, allow_demo=allow_demo)
        if not s or not s.closes:
            continue
        last_px = float(s.closes[-1])
        hit = (al.condition == "ABOVE" and last_px >= al.target_price) or (
            al.condition == "BELOW" and last_px <= al.target_price
        )
        if hit:
            with transaction(db_path) as conn:
                conn.execute(
                    "UPDATE price_alerts SET status = 'TRIGGERED', triggered_at_utc = ? WHERE alert_id = ?;",
                    (now_utc, al.alert_id),
                )
            triggered.append(
                PriceAlert(
                    alert_id=al.alert_id,
                    symbol=al.symbol,
                    condition=al.condition,
                    target_price=al.target_price,
                    status="TRIGGERED",
                    created_at_utc=al.created_at_utc,
                    triggered_at_utc=now_utc,
                    last_close=round(last_px, 2),
                )
            )
    return triggered
