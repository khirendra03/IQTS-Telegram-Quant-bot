"""Portfolio backtest performance metrics (Sharpe, Sortino, Calmar, MaxDD, Expectancy)."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class BacktestMetrics:
    starting_capital_inr: float
    final_equity_inr: float
    total_return_pct: float
    cagr_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    max_drawdown_pct: float
    total_trades: int
    win_rate_pct: float
    profit_factor: float
    expectancy_inr: float
    total_charges_inr: float
    ambiguous_exits_count: int


def compute_backtest_metrics(
    equity_curve_paise: list[int],
    trade_net_pnls_paise: list[int],
    total_charges_paise: int,
    ambiguous_exits_count: int,
    trading_days: int,
) -> BacktestMetrics:
    if not equity_curve_paise:
        return BacktestMetrics(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0.0, 0.0, 0.0, 0.0, 0)

    start_p = equity_curve_paise[0]
    end_p = equity_curve_paise[-1]
    start_inr = round(start_p / 100.0, 2)
    end_inr = round(end_p / 100.0, 2)
    tot_ret_pct = ((end_p / start_p) - 1.0) * 100.0 if start_p > 0 else 0.0

    years = max(trading_days / 252.0, 1.0 / 252.0)
    cagr_pct = (((end_p / start_p) ** (1.0 / years)) - 1.0) * 100.0 if start_p > 0 and end_p > 0 else 0.0

    peak = equity_curve_paise[0]
    max_dd = 0.0
    for eq in equity_curve_paise:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((peak - eq) / peak) * 100.0
            if dd > max_dd:
                max_dd = dd

    daily_rets: list[float] = []
    for i in range(1, len(equity_curve_paise)):
        prev = equity_curve_paise[i - 1]
        if prev > 0:
            daily_rets.append((equity_curve_paise[i] / prev) - 1.0)

    sharpe = 0.0
    sortino = 0.0
    if len(daily_rets) >= 2:
        mean_r = sum(daily_rets) / len(daily_rets)
        var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
        std_r = math.sqrt(var_r)
        if std_r > 0:
            sharpe = (mean_r / std_r) * math.sqrt(252.0)
        down_rets = [r for r in daily_rets if r < 0]
        if down_rets:
            down_dev = math.sqrt(sum(r ** 2 for r in down_rets) / len(daily_rets))
            if down_dev > 0:
                sortino = (mean_r / down_dev) * math.sqrt(252.0)

    calmar = (cagr_pct / max_dd) if max_dd > 0 else 0.0

    total_trades = len(trade_net_pnls_paise)
    wins = [p for p in trade_net_pnls_paise if p > 0]
    losses = [p for p in trade_net_pnls_paise if p <= 0]
    win_rate = (len(wins) / total_trades) * 100.0 if total_trades > 0 else 0.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    expectancy_inr = (sum(trade_net_pnls_paise) / total_trades / 100.0) if total_trades > 0 else 0.0

    return BacktestMetrics(
        starting_capital_inr=start_inr,
        final_equity_inr=end_inr,
        total_return_pct=round(tot_ret_pct, 2),
        cagr_pct=round(cagr_pct, 2),
        sharpe_ratio=round(sharpe, 2),
        sortino_ratio=round(sortino, 2),
        calmar_ratio=round(calmar, 2),
        max_drawdown_pct=round(max_dd, 2),
        total_trades=total_trades,
        win_rate_pct=round(win_rate, 2),
        profit_factor=round(profit_factor, 2),
        expectancy_inr=round(expectancy_inr, 2),
        total_charges_inr=round(total_charges_paise / 100.0, 2),
        ambiguous_exits_count=ambiguous_exits_count,
    )
