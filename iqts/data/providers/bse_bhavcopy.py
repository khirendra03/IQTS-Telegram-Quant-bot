"""BSE Equity Bhavcopy CSV/ZIP importer (in-memory, schema-aware, SHA-256 provenance)."""

from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.calendar import IST
from iqts.data.providers.nse_udiff import BhavcopyImportSummary
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.universe.security_master import resolve_symbol


def _parse_bse_date(raw: str, filename: str) -> datetime:
    val = raw.strip()
    if val:
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d/%m/%Y"):
            try:
                return datetime.strptime(val[:11], fmt).replace(hour=15, minute=30, tzinfo=IST).astimezone(timezone.utc)
            except ValueError:
                continue
    # Fallback: extract DDMMYY or YYYYMMDD from filename e.g. EQ_ISINCODE_111226.CSV or BhavCopy_BSE_CM_..._20261211_...
    m8 = re.search(r"(20\d{6})", filename)
    if m8:
        return datetime.strptime(m8.group(1), "%Y%m%d").replace(hour=15, minute=30, tzinfo=IST).astimezone(timezone.utc)
    m6 = re.search(r"(\d{6})", filename)
    if m6:
        return datetime.strptime(m6.group(1), "%d%m%y").replace(hour=15, minute=30, tzinfo=IST).astimezone(timezone.utc)
    raise ValueError(f"Cannot determine BSE trading date from row or filename '{filename}'.")


def _extract_csv_text(file_path: Path) -> tuple[str, str, str]:
    raw_bytes = file_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    if file_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_members:
                raise ValueError("BSE Bhavcopy ZIP contains no CSV member.")
            member = csv_members[0]
            return zf.read(member).decode("utf-8-sig"), sha, f"{file_path.name}:{member}"
    return raw_bytes.decode("utf-8-sig"), sha, file_path.name


def import_bse_bhavcopy(
    db_path: Path,
    file_path: Path,
    holidays: dict[str, str] | None = None,
) -> BhavcopyImportSummary:
    """Import BSE UDiFF or EQ_ISINCODE Bhavcopy CSV/ZIP into market_bars with exchange='BSE'."""
    if not file_path.exists():
        raise FileNotFoundError(f"BSE Bhavcopy not found: {file_path}")

    text, file_hash, source_ref = _extract_csv_text(file_path)
    reader = csv.DictReader(io.StringIO(text))
    headers = set(reader.fieldnames or [])

    udiff_cols = {"TradDt", "TckrSymb", "ISIN", "OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTradgVol"}
    legacy_cols = {"SC_CODE", "OPEN", "HIGH", "LOW", "CLOSE"}
    is_udiff = udiff_cols.issubset(headers)
    is_legacy = legacy_cols.issubset(headers)
    if not (is_udiff or is_legacy):
        raise ValueError(f"Unsupported BSE Bhavcopy schema; headers={sorted(headers)}")

    by_inst: dict[str, list[OHLCVBar]] = {}
    total_rows = 0
    rejected = 0

    for row in reader:
        total_rows += 1
        if is_udiff:
            isin = (row.get("ISIN") or "").strip().upper()
            sym = (row.get("TckrSymb") or "").strip().upper()
            date_raw = row.get("TradDt") or ""
            o_raw, h_raw, l_raw, c_raw, v_raw = (
                row["OpnPric"], row["HghPric"], row["LwPric"], row["ClsPric"], row.get("TtlTradgVol") or 0
            )
        else:
            isin = (row.get("ISIN_CODE") or "").strip().upper()
            sym = (row.get("SC_CODE") or "").strip().upper()
            date_raw = row.get("TRADING_DATE") or row.get("DATE") or ""
            o_raw, h_raw, l_raw, c_raw = row["OPEN"], row["HIGH"], row["LOW"], row["CLOSE"]
            v_raw = row.get("NO_OF_SHRS") or row.get("VOLUME") or 0

        inst = resolve_symbol(db_path, isin) or resolve_symbol(db_path, sym)
        if not inst:
            rejected += 1
            continue

        try:
            ts_utc = _parse_bse_date(date_raw, file_path.name)
            bar = OHLCVBar(
                instrument_id=inst.instrument_id,
                exchange="BSE",
                timeframe="1d",
                market_timestamp_utc=ts_utc,
                open=float(o_raw),
                high=float(h_raw),
                low=float(l_raw),
                close=float(c_raw),
                volume=float(v_raw),
                adjustment_status="UNADJUSTED",
                provider="bse_bhavcopy",
                source_reference=source_ref,
            )
            by_inst.setdefault(inst.instrument_id, []).append(bar)
        except Exception:
            rejected += 1

    saved = 0
    now_utc = datetime.now(timezone.utc).isoformat()
    for inst_id, bars in by_inst.items():
        rep = validate_bars(bars, holidays=holidays)
        rejected += rep.rejected_count
        if rep.issues:
            log_data_quality_issues(db_path, "bse_bhavcopy", inst_id, rep.issues)
        if rep.valid_bars:
            with transaction(db_path) as conn:
                for b in rep.valid_bars:
                    conn.execute(
                        """
                        INSERT INTO market_bars (
                            instrument_id, exchange, timeframe, market_timestamp_utc,
                            open, high, low, close, volume, currency,
                            adjustment_status, provider, data_quality_status,
                            data_quality_score, source_reference, retrieved_at_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(instrument_id, exchange, timeframe, market_timestamp_utc, adjustment_status)
                        DO UPDATE SET
                            open = excluded.open, high = excluded.high, low = excluded.low,
                            close = excluded.close, volume = excluded.volume,
                            provider = excluded.provider, data_quality_score = excluded.data_quality_score,
                            source_reference = excluded.source_reference, retrieved_at_utc = excluded.retrieved_at_utc;
                        """,
                        (
                            b.instrument_id, b.exchange, b.timeframe, b.market_timestamp_utc.isoformat(),
                            b.open, b.high, b.low, b.close, b.volume, b.currency,
                            b.adjustment_status, b.provider, "OFFICIAL_EXCHANGE", rep.data_quality_score,
                            b.source_reference, now_utc,
                        ),
                    )
            saved += len(rep.valid_bars)

    status = "COMPLETED" if saved > 0 else "NO_ELIGIBLE_ROWS"
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO data_imports (
                import_id, provider, exchange, source_filename, sha256,
                records_total, records_saved, records_rejected, status, imported_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                f"IMP-{uuid.uuid4().hex[:10].upper()}",
                "bse_bhavcopy",
                "BSE",
                file_path.name,
                file_hash,
                total_rows,
                saved,
                rejected,
                status,
                now_utc,
            ),
        )

    return BhavcopyImportSummary(
        provider="bse_bhavcopy",
        exchange="BSE",
        source_filename=file_path.name,
        sha256=file_hash,
        records_total=total_rows,
        records_saved=saved,
        records_rejected=rejected,
        status=status,
    )
