"""Walk-Forward Validation & Anti-Look-Ahead Verification Suite (v1.0.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from iqts.backtest.engine import BacktestResult, run_portfolio_backtest
from iqts.backtest.metrics import BacktestMetrics
from iqts.data.calendar import IST
from iqts.data.reader import BarSeries


@dataclass(frozen=True)
class WalkForwardWindow:
    window_index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    train_metrics: BacktestMetrics
    test_metrics: BacktestMetrics


def run_walk_forward(
    db_path: Path,
    strategy_cfg: dict[str, Any] | None = None,
    risk_policy: dict[str, Any] | None = None,
    train_bars: int = 252,
    test_bars: int = 63,
    allow_demo: bool = False,
    series_override: dict[str, BarSeries] | None = None,
    bench_override: BarSeries | None = None,
) -> list[WalkForwardWindow]:
    """Run rolling chronological train/out-of-sample walk-forward splits."""
    full_res = run_portfolio_backtest(
        db_path=db_path,
        strategy_cfg=strategy_cfg,
        risk_policy=risk_policy,
        allow_demo=allow_demo,
        series_override=series_override,
        bench_override=bench_override,
    )
    dates = full_res.equity_curve_dates
    if len(dates) < train_bars + test_bars:
        return []

    windows: list[WalkForwardWindow] = []
    idx = 0
    win_num = 1
    while idx + train_bars + test_bars <= len(dates):
        tr_start = dates[idx]
        tr_end = dates[idx + train_bars - 1]
        te_start = dates[idx + train_bars]
        te_end = dates[idx + train_bars + test_bars - 1]

        tr_res = run_portfolio_backtest(
            db_path=db_path,
            strategy_cfg=strategy_cfg,
            risk_policy=risk_policy,
            start_date=tr_start,
            end_date=tr_end,
            allow_demo=allow_demo,
            series_override=series_override,
            bench_override=bench_override,
        )
        te_res = run_portfolio_backtest(
            db_path=db_path,
            strategy_cfg=strategy_cfg,
            risk_policy=risk_policy,
            start_date=te_start,
            end_date=te_end,
            allow_demo=allow_demo,
            series_override=series_override,
            bench_override=bench_override,
        )
        windows.append(
            WalkForwardWindow(
                window_index=win_num,
                train_start=tr_start,
                train_end=tr_end,
                test_start=te_start,
                test_end=te_end,
                train_metrics=tr_res.metrics,
                test_metrics=te_res.metrics,
            )
        )
        idx += test_bars
        win_num += 1
    return windows


def check_no_lookahead(
    db_path: Path,
    series_map: dict[str, BarSeries],
    bench_series: BarSeries | None,
    cutoff_date: str,
    strategy_cfg: dict[str, Any] | None = None,
    risk_policy: dict[str, Any] | None = None,
) -> bool:
    """Freqtrade-inspired future-candle mutation test: mutating bars > cutoff_date
    must not alter any trades or equity values on or before cutoff_date.
    """
    base_res: BacktestResult = run_portfolio_backtest(
        db_path=db_path,
        strategy_cfg=strategy_cfg,
        risk_policy=risk_policy,
        end_date=cutoff_date,
        series_override=series_map,
        bench_override=bench_series,
    )

    mutated: dict[str, BarSeries] = {}
    for sym, s in series_map.items():
        new_o, new_h, new_l, new_c, new_v = [], [], [], [], []
        for idx, ts in enumerate(s.timestamps_utc):
            d_str = datetime.fromisoformat(ts).astimezone(IST).date().isoformat()
            mult = 1.0 if d_str <= cutoff_date else 5.0
            new_o.append(s.opens[idx] * mult)
            new_h.append(s.highs[idx] * mult)
            new_l.append(s.lows[idx] * mult)
            new_c.append(s.closes[idx] * mult)
            new_v.append(s.volumes[idx] * mult)
        mutated[sym] = BarSeries(
            instrument_id=s.instrument_id,
            symbol=s.symbol,
            exchange=s.exchange,
            sector=s.sector,
            timestamps_utc=list(s.timestamps_utc),
            opens=new_o,
            highs=new_h,
            lows=new_l,
            closes=new_c,
            volumes=new_v,
            min_quality_score=s.min_quality_score,
            provider=s.provider,
        )

    mut_res: BacktestResult = run_portfolio_backtest(
        db_path=db_path,
        strategy_cfg=strategy_cfg,
        risk_policy=risk_policy,
        end_date=cutoff_date,
        series_override=mutated,
        bench_override=bench_series,
    )
    return (
        base_res.equity_curve_inr == mut_res.equity_curve_inr
        and base_res.trades == mut_res.trades
        and base_res.signals_generated == mut_res.signals_generated
    )
