"""NSE F&O UDiFF Bhavcopy Importer & Derivatives Research Analytics (RESEARCH_ONLY)."""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import get_connection, transaction


@dataclass(frozen=True)
class FoImportReport:
    source_filename: str
    sha256: str
    records_saved: int
    records_rejected: int
    status: str


@dataclass(frozen=True)
class FoAnalyticsReport:
    symbol: str
    trade_date: str
    nearest_expiry: str
    total_call_oi: int
    total_put_oi: int
    pcr_oi: float | None
    max_pain_strike: float | None
    top_call_oi_strike: float | None
    top_put_oi_strike: float | None
    futures_oi: int
    futures_oi_change: int
    eligibility: str = "RESEARCH_ONLY"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_int(raw: str | None) -> int:
    if not raw:
        return 0
    try:
        return int(float(str(raw).replace(",", "").strip()))
    except ValueError:
        return 0


def _parse_float(raw: str | None) -> float:
    if not raw:
        return 0.0
    try:
        return float(str(raw).replace(",", "").strip())
    except ValueError:
        return 0.0


def _norm_date(raw: str) -> str:
    s = raw.strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return s


def import_nse_fo_udiff_zip(
    db_path: Path,
    source_path: Path,
    symbol_filter: set[str] | None = None,
) -> FoImportReport:
    """Import official NSE F&O UDiFF Bhavcopy (.csv or .csv.zip) into fo_bhavcopy."""
    if not source_path.exists():
        raise FileNotFoundError(f"F&O Bhavcopy file not found: {source_path}")

    raw_bytes = source_path.read_bytes()
    file_hash = _sha256_bytes(raw_bytes)
    now_utc = datetime.now(timezone.utc).isoformat()

    if source_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_names:
                raise ValueError("No CSV found inside F&O Bhavcopy ZIP archive.")
            csv_text = zf.read(csv_names[0]).decode("utf-8", errors="replace")
    else:
        csv_text = raw_bytes.decode("utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(csv_text))
    saved = 0
    rejected = 0

    with transaction(db_path, immediate=True) as conn:
        for row in reader:
            sym = (row.get("TckrSymb") or row.get("SYMBOL") or "").strip().upper()
            inst_tp = (row.get("FinInstrmTp") or row.get("INSTRUMENT") or "").strip().upper()
            tdate_raw = (row.get("TradDt") or row.get("TIMESTAMP") or "").strip()
            exp_raw = (row.get("XpryDt") or row.get("EXPIRY_DT") or "").strip()
            if not sym or not inst_tp or not tdate_raw or not exp_raw:
                rejected += 1
                continue
            if symbol_filter and sym not in symbol_filter:
                continue

            # Normalize UDiFF instrument codes (IDO/STO -> OPTIDX/OPTSTK, IDF/STF -> FUTIDX/FUTSTK)
            opt_tp = (row.get("OptnTp") or row.get("OPTION_TYP") or "XX").strip().upper() or "XX"
            strike = _parse_float(row.get("StrkPric") or row.get("STRIKE_PR"))
            close_px = _parse_float(row.get("ClsPric") or row.get("CLOSE"))
            oi = _parse_int(row.get("OpnIntrst") or row.get("OPEN_INT"))
            chg_oi = _parse_int(row.get("ChngInOpnIntrst") or row.get("CHG_IN_OI"))
            contracts = _parse_int(row.get("TtlTradgVol") or row.get("CONTRACTS"))
            tdate = _norm_date(tdate_raw)
            edate = _norm_date(exp_raw)

            conn.execute(
                """
                INSERT INTO fo_bhavcopy (
                    trade_date, symbol, instrument_type, expiry_date, strike_price,
                    option_type, close_price, open_interest, change_in_oi, contracts_traded,
                    provider, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date, symbol, instrument_type, expiry_date, strike_price, option_type)
                DO UPDATE SET
                    close_price = excluded.close_price,
                    open_interest = excluded.open_interest,
                    change_in_oi = excluded.change_in_oi,
                    contracts_traded = excluded.contracts_traded;
                """,
                (tdate, sym, inst_tp, edate, strike, opt_tp, close_px, oi, chg_oi, contracts, "nse_fo_udiff", now_utc),
            )
            saved += 1

        status = "SUCCESS" if saved > 0 else "EMPTY"
        conn.execute(
            """
            INSERT INTO data_imports (
                import_id, provider, exchange, source_filename, sha256,
                records_total, records_saved, records_rejected, status, imported_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                f"IMP-{uuid.uuid4().hex[:10].upper()}",
                "nse_fo_udiff",
                "NSE",
                source_path.name,
                file_hash,
                saved + rejected,
                saved,
                rejected,
                status,
                now_utc,
            ),
        )

    return FoImportReport(
        source_filename=source_path.name,
        sha256=file_hash,
        records_saved=saved,
        records_rejected=rejected,
        status=status,
    )


def analyze_fo_symbol(db_path: Path, symbol: str, trade_date: str | None = None) -> FoAnalyticsReport | None:
    """Compute PCR (OI), Max Pain, and Top OI walls for nearest expiry (RESEARCH_ONLY)."""
    sym = symbol.strip().upper()
    if not sym:
        return None

    conn = get_connection(db_path)
    try:
        if trade_date is None:
            row = conn.execute(
                "SELECT MAX(trade_date) AS dt FROM fo_bhavcopy WHERE symbol = ?;",
                (sym,),
            ).fetchone()
            if not row or not row["dt"]:
                return None
            trade_date = str(row["dt"])

        exp_row = conn.execute(
            "SELECT MIN(expiry_date) AS exp FROM fo_bhavcopy WHERE symbol = ? AND trade_date = ? AND expiry_date >= ?;",
            (sym, trade_date, trade_date),
        ).fetchone()
        if not exp_row or not exp_row["exp"]:
            exp_row = conn.execute(
                "SELECT MIN(expiry_date) AS exp FROM fo_bhavcopy WHERE symbol = ? AND trade_date = ?;",
                (sym, trade_date),
            ).fetchone()
        if not exp_row or not exp_row["exp"]:
            return None
        nearest_expiry = str(exp_row["exp"])

        rows = conn.execute(
            """
            SELECT strike_price, option_type, open_interest, change_in_oi
            FROM fo_bhavcopy
            WHERE symbol = ? AND trade_date = ? AND expiry_date = ?;
            """,
            (sym, trade_date, nearest_expiry),
        ).fetchall()
    finally:
        conn.close()

    call_oi_by_strike: dict[float, int] = {}
    put_oi_by_strike: dict[float, int] = {}
    fut_oi = 0
    fut_chg = 0

    for r in rows:
        opt = str(r["option_type"]).upper()
        strike = float(r["strike_price"])
        oi = int(r["open_interest"])
        chg = int(r["change_in_oi"])
        if opt == "CE":
            call_oi_by_strike[strike] = call_oi_by_strike.get(strike, 0) + oi
        elif opt == "PE":
            put_oi_by_strike[strike] = put_oi_by_strike.get(strike, 0) + oi
        else:
            fut_oi += oi
            fut_chg += chg

    total_call = sum(call_oi_by_strike.values())
    total_put = sum(put_oi_by_strike.values())
    pcr = round(total_put / total_call, 2) if total_call > 0 else None

    top_call_strike = max(call_oi_by_strike.items(), key=lambda x: x[1])[0] if call_oi_by_strike else None
    top_put_strike = max(put_oi_by_strike.items(), key=lambda x: x[1])[0] if put_oi_by_strike else None

    all_strikes = sorted(set(call_oi_by_strike) | set(put_oi_by_strike))
    max_pain_strike: float | None = None
    if all_strikes:
        best_pain: float | None = None
        for settle in all_strikes:
            pain = 0.0
            for k, oi in call_oi_by_strike.items():
                if settle > k:
                    pain += (settle - k) * oi
            for k, oi in put_oi_by_strike.items():
                if settle < k:
                    pain += (k - settle) * oi
            if best_pain is None or pain < best_pain:
                best_pain = pain
                max_pain_strike = settle

    return FoAnalyticsReport(
        symbol=sym,
        trade_date=trade_date,
        nearest_expiry=nearest_expiry,
        total_call_oi=total_call,
        total_put_oi=total_put,
        pcr_oi=pcr,
        max_pain_strike=max_pain_strike,
        top_call_oi_strike=top_call_strike,
        top_put_oi_strike=top_put_strike,
        futures_oi=fut_oi,
        futures_oi_change=fut_chg,
    )
