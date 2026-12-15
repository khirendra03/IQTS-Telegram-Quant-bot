"""Canonical NSE/BSE Security Master backed by SQLite."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iqts.database.connection import get_connection, transaction


@dataclass(frozen=True)
class Instrument:
    instrument_id: str
    company_name: str
    isin: str | None = None
    nse_symbol: str | None = None
    bse_code: str | None = None
    exchange_primary: str = "NSE"
    segment: str = "CM"
    instrument_type: str = "EQ"
    sector: str | None = None
    lot_size: int = 1
    is_liquid_universe: bool = True
    trading_status: str = "ACTIVE"


def normalize_symbol_token(raw: str) -> tuple[str, str | None]:
    """Strip .NS/.BO suffixes or NSE:/BSE: prefixes and return (clean_token, inferred_exchange)."""
    tok = raw.strip().upper()
    if tok.startswith("NSE:"):
        return tok[4:], "NSE"
    if tok.startswith("BSE:"):
        return tok[4:], "BSE"
    if tok.endswith(".NS"):
        return tok[:-3], "NSE"
    if tok.endswith(".BO"):
        return tok[:-3], "BSE"
    return tok, None


def upsert_instrument(db_path: Path, inst: Instrument) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO symbols (
                instrument_id, isin, company_name, nse_symbol, bse_code,
                exchange_primary, segment, instrument_type, sector,
                lot_size, is_liquid_universe, trading_status, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id) DO UPDATE SET
                isin = COALESCE(excluded.isin, symbols.isin),
                company_name = excluded.company_name,
                nse_symbol = COALESCE(excluded.nse_symbol, symbols.nse_symbol),
                bse_code = COALESCE(excluded.bse_code, symbols.bse_code),
                exchange_primary = excluded.exchange_primary,
                segment = excluded.segment,
                instrument_type = excluded.instrument_type,
                sector = COALESCE(excluded.sector, symbols.sector),
                lot_size = excluded.lot_size,
                is_liquid_universe = excluded.is_liquid_universe,
                trading_status = excluded.trading_status,
                updated_at_utc = excluded.updated_at_utc;
            """,
            (
                inst.instrument_id,
                inst.isin,
                inst.company_name,
                inst.nse_symbol.upper() if inst.nse_symbol else None,
                inst.bse_code.upper() if inst.bse_code else None,
                inst.exchange_primary,
                inst.segment,
                inst.instrument_type,
                inst.sector,
                inst.lot_size,
                1 if inst.is_liquid_universe else 0,
                inst.trading_status,
                now_utc,
            ),
        )


def seed_universe_from_config(db_path: Path, items: list[dict[str, Any]]) -> int:
    count = 0
    for item in items:
        isin = item.get("isin")
        nse_sym = item.get("nse_symbol")
        inst_id = str(isin or nse_sym or item.get("bse_code"))
        inst = Instrument(
            instrument_id=inst_id,
            isin=isin,
            company_name=str(item["company_name"]),
            nse_symbol=nse_sym,
            bse_code=item.get("bse_code"),
            exchange_primary=str(item.get("exchange_primary", "NSE")),
            segment=str(item.get("segment", "CM")),
            instrument_type=str(item.get("instrument_type", "EQ")),
            sector=item.get("sector"),
            lot_size=int(item.get("lot_size", 1)),
            is_liquid_universe=bool(item.get("is_liquid_universe", True)),
            trading_status=str(item.get("trading_status", "ACTIVE")),
        )
        upsert_instrument(db_path, inst)
        count += 1
    return count


def resolve_symbol_with_exchange(db_path: Path, query: str | None) -> tuple[Instrument | None, str | None]:
    """Resolve symbol and preserve explicit exchange suffix (.NS/.BO) or prefix (NSE:/BSE:)."""
    if not query or not isinstance(query, str) or not query.strip():
        return None, None
    token, inferred_exch = normalize_symbol_token(query)
    inst = _resolve_by_token(db_path, token)
    if not inst:
        return None, inferred_exch
    if inferred_exch == "BSE" and not inst.bse_code:
        return None, "BSE"
    if inferred_exch == "NSE" and not inst.nse_symbol:
        return None, "NSE"
    return inst, (inferred_exch or inst.exchange_primary)


def resolve_symbol(db_path: Path, query: str | None) -> Instrument | None:
    """Resolve an NSE symbol, BSE scrip code, ISIN, or .NS/.BO ticker to a canonical Instrument."""
    if not query or not isinstance(query, str) or not query.strip():
        return None
    token, _ = normalize_symbol_token(query)
    return _resolve_by_token(db_path, token)


def _resolve_by_token(db_path: Path, token: str) -> Instrument | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM symbols
            WHERE UPPER(instrument_id) = ?
               OR UPPER(isin) = ?
               OR UPPER(nse_symbol) = ?
               OR UPPER(bse_code) = ?
            LIMIT 1;
            """,
            (token, token, token, token),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return None
    return Instrument(
        instrument_id=row["instrument_id"],
        isin=row["isin"],
        company_name=row["company_name"],
        nse_symbol=row["nse_symbol"],
        bse_code=row["bse_code"],
        exchange_primary=row["exchange_primary"],
        segment=row["segment"],
        instrument_type=row["instrument_type"],
        sector=row["sector"],
        lot_size=int(row["lot_size"]),
        is_liquid_universe=bool(row["is_liquid_universe"]),
        trading_status=row["trading_status"],
    )


def import_universe_csv(db_path: Path, csv_path: Path) -> int:
    """Import instruments from a CSV with columns: isin,company_name,nse_symbol,bse_code,sector,is_liquid_universe."""
    count = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            isin = (row.get("isin") or "").strip() or None
            nse_sym = (row.get("nse_symbol") or "").strip().upper() or None
            bse_code = (row.get("bse_code") or "").strip().upper() or None
            company = (row.get("company_name") or nse_sym or bse_code or "").strip()
            if not company or not (isin or nse_sym or bse_code):
                continue
            inst_id = isin or nse_sym or str(bse_code)
            inst = Instrument(
                instrument_id=inst_id,
                isin=isin,
                company_name=company,
                nse_symbol=nse_sym,
                bse_code=bse_code,
                sector=(row.get("sector") or "").strip() or None,
                is_liquid_universe=(row.get("is_liquid_universe", "true").strip().lower() in {"1", "true", "yes"}),
            )
            upsert_instrument(db_path, inst)
            count += 1
    return count


def list_instruments(db_path: Path, liquid_only: bool = False) -> list[Instrument]:
    conn = get_connection(db_path)
    try:
        sql = "SELECT * FROM symbols WHERE trading_status = 'ACTIVE'"
        if liquid_only:
            sql += " AND is_liquid_universe = 1"
        sql += " ORDER BY nse_symbol ASC, company_name ASC;"
        rows = conn.execute(sql).fetchall()
    finally:
        conn.close()
    return [
        Instrument(
            instrument_id=r["instrument_id"],
            isin=r["isin"],
            company_name=r["company_name"],
            nse_symbol=r["nse_symbol"],
            bse_code=r["bse_code"],
            exchange_primary=r["exchange_primary"],
            segment=r["segment"],
            instrument_type=r["instrument_type"],
            sector=r["sector"],
            lot_size=int(r["lot_size"]),
            is_liquid_universe=bool(r["is_liquid_universe"]),
            trading_status=r["trading_status"],
        )
        for r in rows
    ]


def record_universe_membership(
    db_path: Path,
    universe_name: str,
    instrument_id: str,
    effective_from: str,
    effective_to: str | None = None,
    source_reference: str | None = None,
) -> None:
    """Record a point-in-time historical universe membership interval (YYYY-MM-DD)."""
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO universe_membership (
                universe_name, instrument_id, effective_from, effective_to, source_reference, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(universe_name, instrument_id, effective_from) DO UPDATE SET
                effective_to = excluded.effective_to,
                source_reference = COALESCE(excluded.source_reference, universe_membership.source_reference);
            """,
            (universe_name.strip().upper(), instrument_id, effective_from, effective_to, source_reference, now_utc),
        )


def get_universe_as_of(db_path: Path, universe_name: str, as_of_date: str) -> list[Instrument]:
    """Return active instruments belonging to `universe_name` on `as_of_date` (YYYY-MM-DD)."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT s.* FROM symbols s
            INNER JOIN universe_membership u ON s.instrument_id = u.instrument_id
            WHERE UPPER(u.universe_name) = ?
              AND u.effective_from <= ?
              AND (u.effective_to IS NULL OR u.effective_to >= ?)
              AND s.trading_status = 'ACTIVE'
            ORDER BY s.nse_symbol ASC, s.company_name ASC;
            """,
            (universe_name.strip().upper(), as_of_date, as_of_date),
        ).fetchall()
    finally:
        conn.close()
    return [
        Instrument(
            instrument_id=r["instrument_id"],
            isin=r["isin"],
            company_name=r["company_name"],
            nse_symbol=r["nse_symbol"],
            bse_code=r["bse_code"],
            exchange_primary=r["exchange_primary"],
            segment=r["segment"],
            instrument_type=r["instrument_type"],
            sector=r["sector"],
            lot_size=int(r["lot_size"]),
            is_liquid_universe=bool(r["is_liquid_universe"]),
            trading_status=r["trading_status"],
        )
        for r in rows
    ]
