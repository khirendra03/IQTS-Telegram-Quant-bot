"""Engine 7: Fundamental Analysis, Completeness Guard & Peter Lynch Classifier."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iqts.database.connection import get_connection, transaction
from iqts.universe.security_master import resolve_symbol

METRIC_FIELDS = (
    "revenue_cagr_pct",
    "eps_cagr_pct",
    "roe_pct",
    "roce_pct",
    "operating_margin_pct",
    "debt_to_equity",
    "interest_coverage",
    "ocf_inr",
    "fcf_inr",
    "pe_ratio",
    "pb_ratio",
    "ev_ebitda",
    "earnings_consistency_years",
)


@dataclass(frozen=True)
class FundamentalEvaluation:
    symbol: str
    as_of_date: str
    score: int | None
    data_completeness_pct: float
    status: str  # EVALUATED or INSUFFICIENT_DATA
    lynch_category: str
    provider: str


def _f(val: Any) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    return float(val)


def upsert_fundamentals(
    db_path: Path,
    symbol_or_isin: str,
    as_of_date: str,
    metrics: dict[str, Any],
    provider: str = "screener_csv",
) -> None:
    inst = resolve_symbol(db_path, symbol_or_isin)
    if not inst:
        raise ValueError(f"Unknown symbol '{symbol_or_isin}' in Security Master.")
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO fundamentals (
                instrument_id, as_of_date, revenue_cagr_pct, eps_cagr_pct,
                roe_pct, roce_pct, operating_margin_pct, debt_to_equity,
                interest_coverage, ocf_inr, fcf_inr, pe_ratio, pb_ratio,
                ev_ebitda, earnings_consistency_years, dividend_yield_pct,
                provider, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(instrument_id, as_of_date) DO UPDATE SET
                revenue_cagr_pct = excluded.revenue_cagr_pct,
                eps_cagr_pct = excluded.eps_cagr_pct,
                roe_pct = excluded.roe_pct,
                roce_pct = excluded.roce_pct,
                operating_margin_pct = excluded.operating_margin_pct,
                debt_to_equity = excluded.debt_to_equity,
                interest_coverage = excluded.interest_coverage,
                ocf_inr = excluded.ocf_inr,
                fcf_inr = excluded.fcf_inr,
                pe_ratio = excluded.pe_ratio,
                pb_ratio = excluded.pb_ratio,
                ev_ebitda = excluded.ev_ebitda,
                earnings_consistency_years = excluded.earnings_consistency_years,
                dividend_yield_pct = excluded.dividend_yield_pct,
                provider = excluded.provider,
                updated_at_utc = excluded.updated_at_utc;
            """,
            (
                inst.instrument_id,
                as_of_date,
                _f(metrics.get("revenue_cagr_pct")),
                _f(metrics.get("eps_cagr_pct")),
                _f(metrics.get("roe_pct")),
                _f(metrics.get("roce_pct")),
                _f(metrics.get("operating_margin_pct")),
                _f(metrics.get("debt_to_equity")),
                _f(metrics.get("interest_coverage")),
                _f(metrics.get("ocf_inr")),
                _f(metrics.get("fcf_inr")),
                _f(metrics.get("pe_ratio")),
                _f(metrics.get("pb_ratio")),
                _f(metrics.get("ev_ebitda")),
                int(metrics["earnings_consistency_years"]) if metrics.get("earnings_consistency_years") not in (None, "") else None,
                _f(metrics.get("dividend_yield_pct")),
                provider,
                now_utc,
            ),
        )


def import_fundamentals_csv(db_path: Path, csv_path: Path, provider: str = "screener_csv") -> int:
    count = 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            sym = (row.get("symbol") or row.get("isin") or "").strip()
            as_of = (row.get("as_of_date") or "").strip()
            if not sym:
                continue
            if not as_of:
                raise ValueError(f"Missing as_of_date for fundamental row '{sym}'.")
            upsert_fundamentals(db_path, sym, as_of, row, provider=provider)
            count += 1
    return count


def classify_peter_lynch(row: dict[str, Any]) -> str:
    eps_g = _f(row.get("eps_cagr_pct"))
    rev_g = _f(row.get("revenue_cagr_pct"))
    roe = _f(row.get("roe_pct"))
    pb = _f(row.get("pb_ratio"))
    de = _f(row.get("debt_to_equity"))
    pe = _f(row.get("pe_ratio"))

    if eps_g is not None and eps_g >= 20.0 and (rev_g is None or rev_g >= 15.0):
        return "FAST_GROWER"
    if eps_g is not None and 8.0 <= eps_g < 20.0 and roe is not None and roe >= 15.0:
        return "STALWART"
    if pb is not None and pb <= 1.2 and (de is None or de <= 0.6):
        return "ASSET_PLAY"
    if eps_g is not None and eps_g < 0 and pe is not None and pe > 0:
        return "TURNAROUND"
    if roe is not None:
        return "CYCLICAL"
    return "UNCLASSIFIED"


def evaluate_fundamentals(
    db_path: Path,
    symbol_or_isin: str,
    min_completeness_pct: float = 60.0,
) -> FundamentalEvaluation | None:
    inst = resolve_symbol(db_path, symbol_or_isin)
    if not inst:
        return None
    conn = get_connection(db_path)
    try:
        r = conn.execute(
            "SELECT * FROM fundamentals WHERE instrument_id = ? ORDER BY as_of_date DESC LIMIT 1;",
            (inst.instrument_id,),
        ).fetchone()
    finally:
        conn.close()

    if not r:
        return FundamentalEvaluation(
            symbol=inst.nse_symbol or inst.instrument_id,
            as_of_date="None",
            score=None,
            data_completeness_pct=0.0,
            status="INSUFFICIENT_DATA",
            lynch_category="UNCLASSIFIED",
            provider="None",
        )

    row = dict(r)
    present = sum(1 for k in METRIC_FIELDS if row.get(k) is not None)
    completeness = round(present / len(METRIC_FIELDS) * 100.0, 1)
    lynch = classify_peter_lynch(row)

    if completeness < min_completeness_pct:
        return FundamentalEvaluation(
            symbol=inst.nse_symbol or inst.instrument_id,
            as_of_date=str(row["as_of_date"]),
            score=None,
            data_completeness_pct=completeness,
            status="INSUFFICIENT_DATA",
            lynch_category=lynch,
            provider=str(row["provider"]),
        )

    score = 0
    # Growth (20)
    rev_g = row.get("revenue_cagr_pct")
    eps_g = row.get("eps_cagr_pct")
    if rev_g is not None and rev_g >= 12.0:
        score += 10
    elif rev_g is not None and rev_g >= 6.0:
        score += 5
    if eps_g is not None and eps_g >= 15.0:
        score += 10
    elif eps_g is not None and eps_g >= 8.0:
        score += 5

    # Profitability (20)
    roe = row.get("roe_pct")
    roce = row.get("roce_pct")
    if roe is not None and roe >= 15.0:
        score += 10
    elif roe is not None and roe >= 10.0:
        score += 5
    if roce is not None and roce >= 15.0:
        score += 10
    elif roce is not None and roce >= 10.0:
        score += 5

    # Financial health (20)
    de = row.get("debt_to_equity")
    ic = row.get("interest_coverage")
    if de is not None and de <= 0.5:
        score += 10
    elif de is not None and de <= 1.0:
        score += 5
    if ic is not None and ic >= 4.0:
        score += 10
    elif ic is not None and ic >= 2.0:
        score += 5

    # Cash flow (15)
    ocf = row.get("ocf_inr")
    fcf = row.get("fcf_inr")
    if ocf is not None and ocf > 0:
        score += 8
    if fcf is not None and fcf > 0:
        score += 7

    # Valuation (15)
    pe = row.get("pe_ratio")
    ev = row.get("ev_ebitda")
    if pe is not None and 0 < pe <= 25.0:
        score += 8
    elif pe is not None and 0 < pe <= 40.0:
        score += 4
    if ev is not None and 0 < ev <= 15.0:
        score += 7
    elif ev is not None and 0 < ev <= 25.0:
        score += 3

    # Stability (10)
    cons = row.get("earnings_consistency_years")
    if cons is not None and cons >= 5:
        score += 10
    elif cons is not None and cons >= 3:
        score += 5

    return FundamentalEvaluation(
        symbol=inst.nse_symbol or inst.instrument_id,
        as_of_date=str(row["as_of_date"]),
        score=score,
        data_completeness_pct=completeness,
        status="EVALUATED",
        lynch_category=lynch,
        provider=str(row["provider"]),
    )
