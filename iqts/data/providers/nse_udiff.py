"""NSE CM-UDiFF Common Bhavcopy ZIP importer (in-memory, schema-aware, SHA-256 provenance)."""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.data.calendar import IST
from iqts.data.validator import OHLCVBar, log_data_quality_issues, validate_bars
from iqts.database.connection import transaction
from iqts.universe.security_master import resolve_symbol

REQUIRED_UDIFF_COLUMNS = frozenset({
    "TradDt", "TckrSymb", "SctySrs", "ISIN",
    "OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTradgVol",
})


@dataclass(frozen=True)
class BhavcopyImportSummary:
    provider: str
    exchange: str
    source_filename: str
    sha256: str
    records_total: int
    records_saved: int
    records_rejected: int
    status: str


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_udiff_date(raw: str) -> datetime:
    val = raw.strip()
    dt = datetime.strptime(val[:10], "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=IST)
    return dt.astimezone(timezone.utc)


def import_nse_udiff_zip(
    db_path: Path,
    zip_path: Path,
    allowed_series: set[str] | None = None,
    holidays: dict[str, str] | None = None,
) -> BhavcopyImportSummary:
    """Import BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip without extracting to disk."""
    if not zip_path.exists():
        raise FileNotFoundError(f"UDiFF ZIP not found: {zip_path}")

    raw_bytes = zip_path.read_bytes()
    file_hash = _sha256_bytes(raw_bytes)
    series_filter = {s.upper() for s in (allowed_series or {"EQ"})}

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_members:
            raise ValueError("UDiFF ZIP contains no CSV member.")
        member_name = csv_members[0]
        with zf.open(member_name, "r") as member_fh:
            text_stream = io.TextIOWrapper(member_fh, encoding="utf-8-sig", newline="")
            reader = csv.DictReader(text_stream)
            headers = set(reader.fieldnames or [])
            missing = REQUIRED_UDIFF_COLUMNS - headers
            if missing:
                raise ValueError(f"Unsupported NSE UDiFF schema; missing columns: {sorted(missing)}")

            by_inst: dict[str, list[OHLCVBar]] = {}
            total_rows = 0
            rejected = 0

            for row in reader:
                total_rows += 1
                srs = (row.get("SctySrs") or "").strip().upper()
                if srs not in series_filter:
                    continue

                isin = (row.get("ISIN") or "").strip().upper()
                sym = (row.get("TckrSymb") or "").strip().upper()
                inst = resolve_symbol(db_path, isin) or resolve_symbol(db_path, sym)
                if not inst:
                    rejected += 1
                    continue

                try:
                    ts_utc = _parse_udiff_date(row["TradDt"])
                    bar = OHLCVBar(
                        instrument_id=inst.instrument_id,
                        exchange="NSE",
                        timeframe="1d",
                        market_timestamp_utc=ts_utc,
                        open=float(row["OpnPric"]),
                        high=float(row["HghPric"]),
                        low=float(row["LwPric"]),
                        close=float(row["ClsPric"]),
                        volume=float(row["TtlTradgVol"] or 0),
                        adjustment_status="UNADJUSTED",
                        provider="nse_udiff",
                        source_reference=f"{zip_path.name}:{member_name}",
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
            log_data_quality_issues(db_path, "nse_udiff", inst_id, rep.issues)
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
                "nse_udiff",
                "NSE",
                zip_path.name,
                file_hash,
                total_rows,
                saved,
                rejected,
                status,
                now_utc,
            ),
        )

    return BhavcopyImportSummary(
        provider="nse_udiff",
        exchange="NSE",
        source_filename=zip_path.name,
        sha256=file_hash,
        records_total=total_rows,
        records_saved=saved,
        records_rejected=rejected,
        status=status,
    )
