"""IQTS Master Stock Ranker combining Fundamental (25%) + Technical/Momentum (75%)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from iqts.engines.fundamentals import evaluate_fundamentals
from iqts.engines.momentum import run_momentum_ranker


@dataclass(frozen=True)
class MasterRankRow:
    symbol: str
    fundamental_score: int | None
    technical_score: int
    overall_score: float
    lynch_category: str


def run_master_ranker(db_path: Path, allow_demo: bool = False) -> list[MasterRankRow]:
    mom = run_momentum_ranker(db_path, allow_demo=allow_demo)
    out: list[MasterRankRow] = []
    for r in mom.top_momentum:
        f_eval = evaluate_fundamentals(db_path, r.symbol)
        f_score = f_eval.score if (f_eval and f_eval.status == "EVALUATED") else None
        lynch = f_eval.lynch_category if f_eval else "UNCLASSIFIED"
        if f_score is not None:
            overall = round(0.25 * f_score + 0.75 * r.score, 1)
        else:
            overall = round(0.75 * r.score, 1)
        out.append(
            MasterRankRow(
                symbol=r.symbol,
                fundamental_score=f_score,
                technical_score=r.score,
                overall_score=overall,
                lynch_category=lynch,
            )
        )
    out.sort(key=lambda x: x.overall_score, reverse=True)
    return out
