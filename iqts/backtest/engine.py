"""Chronological Event-Driven Portfolio Backtester (integer paise, zero look-ahead, v1.1.0)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from iqts.backtest.fills import simulate_exit_on_bar, simulate_next_open_entry
from iqts.backtest.metrics import BacktestMetrics, compute_backtest_metrics
from iqts.data.calendar import IST
from iqts.data.reader import BarSeries, load_daily_series
from iqts.execution.charges import calculate_charges
from iqts.indicators.technical import atr, date_aligned_relative_strength, ema, prior_donchian_high, relative_volume
from iqts.universe.security_master import get_universe_as_of, list_instruments, resolve_symbol


@dataclass(frozen=True)
class BacktestTrade:
    symbol: str
    exchange: str
    entry_date: str
    exit_date: str
    quantity: int
    entry_price_inr: float
    exit_price_inr: float
    entry_charges_inr: float
    exit_charges_inr: float
    net_pnl_inr: float
    exit_reason: str
    ambiguous: bool = False


@dataclass
class _OpenPos:
    symbol: str
    exchange: str
    entry_date: str
    quantity: int
    entry_price_paise: int
    stop_loss_paise: int
    target_paise: int
    entry_charges_paise: int


@dataclass(frozen=True)
class _QueuedOrder:
    symbol: str
    exchange: str
    planned_entry: float
    stop_loss: float
    target: float
    prev_close: float
    score: int


@dataclass(frozen=True)
class BacktestResult:
    metrics: BacktestMetrics
    trades: list[BacktestTrade] = field(default_factory=list)
    equity_curve_dates: list[str] = field(default_factory=list)
    equity_curve_inr: list[float] = field(default_factory=list)
    signals_generated: int = 0
    orders_skipped_gap_or_risk: int = 0


def _to_paise(val: float) -> int:
    return int((Decimal(str(val)) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def run_portfolio_backtest(
    db_path: Path,
    strategy_cfg: dict[str, Any] | None = None,
    risk_policy: dict[str, Any] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    allow_demo: bool = False,
    slippage_bps: float = 5.0,
    broker_profile: str = "DISCOUNT_ZERO_BROKERAGE",
    dp_charge_paise: int | None = None,
    series_override: dict[str, BarSeries] | None = None,
    bench_override: BarSeries | None = None,
    universe_name: str | None = None,
) -> BacktestResult:
    """Run deterministic chronological portfolio backtest with historical charges."""
    scfg = strategy_cfg or {}
    rpol = risk_policy or {}
    cap = rpol.get("capital_policy", {})

    start_cap_paise = _to_paise(float(cap.get("starting_capital_inr", 20000.0)))
    reserve_paise = _to_paise(float(cap.get("cash_reserve_inr", 2000.0)))
    max_pos = int(cap.get("max_positions", 2))
    max_alloc_inr = float(cap.get("max_position_allocation_inr", 9000.0))
    risk_pct = float(cap.get("risk_per_trade_pct", 0.75)) / 100.0
    max_risk_trade_inr = float(cap.get("max_risk_per_trade_inr", 150.0))
    agg_risk_pct = float(cap.get("aggregate_stop_risk_cap_pct", 1.5)) / 100.0
    max_agg_risk_inr = float(cap.get("max_aggregate_stop_risk_inr", 300.0))

    benchmark_sym = str(scfg.get("benchmark", "NIFTY50"))
    ema_fast_p = int(scfg.get("ema_fast", 50))
    ema_slow_p = int(scfg.get("ema_slow", 200))
    breakout_p = int(scfg.get("breakout_period", 20))
    atr_p = int(scfg.get("atr_period", 14))
    atr_mult = float(scfg.get("atr_stop_multiplier", 2.0))
    rr_ratio = float(scfg.get("reward_risk_ratio", 3.0))
    vol_mult = float(scfg.get("volume_multiplier", 1.5))
    rs_days = int(scfg.get("rs_lookback_days", 126))
    min_score = int(scfg.get("min_score", 70))

    if series_override is not None:
        all_series = dict(series_override)
        bench_series = bench_override
    else:
        bench_inst = resolve_symbol(db_path, benchmark_sym)
        bench_series = (
            load_daily_series(db_path, bench_inst.instrument_id, limit=2500, allow_demo=allow_demo)
            if bench_inst
            else None
        )
        all_series = {}
        for inst in list_instruments(db_path, liquid_only=True):
            if inst.instrument_type == "INDEX":
                continue
            s = load_daily_series(db_path, inst.instrument_id, limit=2500, allow_demo=allow_demo)
            if s and len(s.closes) >= max(ema_slow_p, rs_days + 2):
                all_series[s.symbol] = s

    if not all_series:
        m = compute_backtest_metrics([start_cap_paise], [], 0, 0, 0)
        return BacktestResult(metrics=m)

    # Index bars by IST date string YYYY-MM-DD
    date_index: dict[str, dict[str, int]] = {}
    all_dates_set: set[str] = set()
    for sym, s in all_series.items():
        dmap: dict[str, int] = {}
        for idx, ts in enumerate(s.timestamps_utc):
            d_str = datetime.fromisoformat(ts).astimezone(IST).date().isoformat()
            dmap[d_str] = idx
            all_dates_set.add(d_str)
        date_index[sym] = dmap

    bench_date_idx: dict[str, int] = {}
    if bench_series is not None:
        for idx, ts in enumerate(bench_series.timestamps_utc):
            d_str = datetime.fromisoformat(ts).astimezone(IST).date().isoformat()
            bench_date_idx[d_str] = idx

    sorted_dates = sorted(all_dates_set)
    if start_date:
        sorted_dates = [d for d in sorted_dates if d >= start_date]
    if end_date:
        sorted_dates = [d for d in sorted_dates if d <= end_date]

    cash_p = start_cap_paise
    total_charges_p = 0
    open_positions: dict[str, _OpenPos] = {}
    queued_orders: list[_QueuedOrder] = []
    closed_trades: list[BacktestTrade] = []
    equity_curve_p: list[int] = []
    equity_dates: list[str] = []
    signals_gen = 0
    skipped_orders = 0
    ambiguous_exits = 0

    for d_str in sorted_dates:
        trade_dt = date.fromisoformat(d_str)

        # 1. Execute queued T+1 open entries
        if queued_orders:
            queued_orders.sort(key=lambda o: o.score, reverse=True)
            for ord_item in queued_orders:
                if ord_item.symbol in open_positions or len(open_positions) >= max_pos:
                    skipped_orders += 1
                    continue
                b_idx = date_index[ord_item.symbol].get(d_str)
                if b_idx is None:
                    skipped_orders += 1
                    continue
                s = all_series[ord_item.symbol]
                fill = simulate_next_open_entry(
                    bar_open=s.opens[b_idx],
                    bar_volume=s.volumes[b_idx],
                    prev_close=ord_item.prev_close,
                    planned_entry=ord_item.planned_entry,
                    slippage_bps=slippage_bps,
                )
                if not fill.filled:
                    skipped_orders += 1
                    continue

                fill_inr = fill.fill_price_paise / 100.0
                if fill_inr <= ord_item.stop_loss or ord_item.target <= fill_inr:
                    skipped_orders += 1
                    continue

                # Compute current equity & risk budget
                deployed_mtm_p = 0
                open_stop_risk_inr = 0.0
                for pos in open_positions.values():
                    p_idx = date_index[pos.symbol].get(d_str)
                    ltp_p = _to_paise(all_series[pos.symbol].opens[p_idx]) if p_idx is not None else pos.entry_price_paise
                    deployed_mtm_p += pos.quantity * ltp_p
                    open_stop_risk_inr += max(0.0, (pos.entry_price_paise - pos.stop_loss_paise) / 100.0 * pos.quantity)

                eq_inr = (cash_p + deployed_mtm_p) / 100.0
                cash_inr = cash_p / 100.0
                risk_per_share = fill_inr - ord_item.stop_loss
                allowed_trade = min(eq_inr * risk_pct, max_risk_trade_inr)
                allowed_agg = max(0.0, min(eq_inr * agg_risk_pct, max_agg_risk_inr) - open_stop_risk_inr)
                deployable_cash = max(0.0, cash_inr - (reserve_paise / 100.0))

                qty = max(
                    0,
                    min(
                        math.floor(allowed_trade / risk_per_share),
                        math.floor(allowed_agg / risk_per_share),
                        math.floor(max_alloc_inr / fill_inr),
                        math.floor(deployable_cash / fill_inr),
                    ),
                )
                if qty <= 0:
                    skipped_orders += 1
                    continue

                chg = calculate_charges(
                    trade_date=trade_dt,
                    exchange=ord_item.exchange,
                    segment="EQ",
                    product="DELIVERY",
                    side="BUY",
                    quantity=qty,
                    price_paise=fill.fill_price_paise,
                    broker_profile=broker_profile,
                    dp_charge_paise=dp_charge_paise,
                )
                while qty > 0 and (cash_p - qty * fill.fill_price_paise - chg.total_paise) < reserve_paise:
                    qty -= 1
                    if qty > 0:
                        chg = calculate_charges(
                            trade_date=trade_dt,
                            exchange=ord_item.exchange,
                            segment="EQ",
                            product="DELIVERY",
                            side="BUY",
                            quantity=qty,
                            price_paise=fill.fill_price_paise,
                            broker_profile=broker_profile,
                            dp_charge_paise=dp_charge_paise,
                        )
                if qty <= 0:
                    skipped_orders += 1
                    continue

                cash_p -= qty * fill.fill_price_paise + chg.total_paise
                total_charges_p += chg.total_paise
                open_positions[ord_item.symbol] = _OpenPos(
                    symbol=ord_item.symbol,
                    exchange=ord_item.exchange,
                    entry_date=d_str,
                    quantity=qty,
                    entry_price_paise=fill.fill_price_paise,
                    stop_loss_paise=_to_paise(ord_item.stop_loss),
                    target_paise=_to_paise(ord_item.target),
                    entry_charges_paise=chg.total_paise,
                )
            queued_orders = []

        # 2. Check exits on open positions using today's bar
        for sym in list(open_positions.keys()):
            pos = open_positions[sym]
            b_idx = date_index[sym].get(d_str)
            if b_idx is None:
                continue
            s = all_series[sym]
            ex_sim = simulate_exit_on_bar(
                bar_open=s.opens[b_idx],
                bar_high=s.highs[b_idx],
                bar_low=s.lows[b_idx],
                bar_volume=s.volumes[b_idx],
                stop_loss_paise=pos.stop_loss_paise,
                target_paise=pos.target_paise,
                slippage_bps=slippage_bps,
            )
            if ex_sim and ex_sim.filled:
                ex_chg = calculate_charges(
                    trade_date=trade_dt,
                    exchange=pos.exchange,
                    segment="EQ",
                    product="DELIVERY",
                    side="SELL",
                    quantity=pos.quantity,
                    price_paise=ex_sim.fill_price_paise,
                    broker_profile=broker_profile,
                    dp_charge_paise=dp_charge_paise,
                )
                gross_sell_p = pos.quantity * ex_sim.fill_price_paise
                cash_p += gross_sell_p - ex_chg.total_paise
                total_charges_p += ex_chg.total_paise
                net_pnl_p = (ex_sim.fill_price_paise - pos.entry_price_paise) * pos.quantity - (
                    pos.entry_charges_paise + ex_chg.total_paise
                )
                if ex_sim.ambiguous:
                    ambiguous_exits += 1
                closed_trades.append(
                    BacktestTrade(
                        symbol=pos.symbol,
                        exchange=pos.exchange,
                        entry_date=pos.entry_date,
                        exit_date=d_str,
                        quantity=pos.quantity,
                        entry_price_inr=round(pos.entry_price_paise / 100.0, 2),
                        exit_price_inr=round(ex_sim.fill_price_paise / 100.0, 2),
                        entry_charges_inr=round(pos.entry_charges_paise / 100.0, 2),
                        exit_charges_inr=round(ex_chg.total_paise / 100.0, 2),
                        net_pnl_inr=round(net_pnl_p / 100.0, 2),
                        exit_reason=ex_sim.reason,
                        ambiguous=ex_sim.ambiguous,
                    )
                )
                del open_positions[sym]

        # 3. Generate EOD signals strictly from bars <= d_str (zero look-ahead)
        if len(open_positions) < max_pos:
            b_end = bench_date_idx.get(d_str)
            b_ts = bench_series.timestamps_utc[: b_end + 1] if (bench_series and b_end is not None) else None
            b_cl = bench_series.closes[: b_end + 1] if (bench_series and b_end is not None) else None

            pit_allowed: set[str] | None = None
            if universe_name and series_override is None:
                pit_insts = get_universe_as_of(db_path, universe_name, d_str)
                pit_allowed = {(i.nse_symbol or i.bse_code or i.instrument_id).upper() for i in pit_insts}

            for sym, s in all_series.items():
                if sym in open_positions:
                    continue
                if pit_allowed is not None and sym.upper() not in pit_allowed:
                    continue
                b_idx = date_index[sym].get(d_str)
                if b_idx is None or (b_idx + 1) < max(ema_slow_p, rs_days + 1):
                    continue
                closes_slice = s.closes[: b_idx + 1]
                highs_slice = s.highs[: b_idx + 1]
                lows_slice = s.lows[: b_idx + 1]
                vols_slice = s.volumes[: b_idx + 1]
                ts_slice = s.timestamps_utc[: b_idx + 1]

                c = closes_slice[-1]
                e50 = ema(closes_slice, ema_fast_p)
                e200 = ema(closes_slice, ema_slow_p)
                prev_20_hi = prior_donchian_high(highs_slice, breakout_p)
                atr14 = atr(highs_slice, lows_slice, closes_slice, atr_p)
                rvol = relative_volume(vols_slice, breakout_p)
                rs_excess = (
                    date_aligned_relative_strength(ts_slice, closes_slice, b_ts, b_cl, rs_days)
                    if (b_ts is not None and b_cl is not None)
                    else None
                )
                if None in (e50, e200, prev_20_hi, atr14, rvol, rs_excess) or atr14 <= 0:
                    continue
                assert e50 is not None and e200 is not None and prev_20_hi is not None and atr14 is not None and rvol is not None and rs_excess is not None

                if not (c > e50 and e50 > e200 and c > prev_20_hi and rvol >= vol_mult and rs_excess > 0):
                    continue

                score = 80 if rs_excess > 0.05 else 72
                if score < min_score:
                    continue

                stop = round(c - atr_mult * atr14, 2)
                if stop <= 0 or stop >= c:
                    continue
                target = round(c + rr_ratio * (c - stop), 2)
                signals_gen += 1
                queued_orders.append(
                    _QueuedOrder(
                        symbol=sym,
                        exchange=s.exchange,
                        planned_entry=round(c, 2),
                        stop_loss=stop,
                        target=target,
                        prev_close=c,
                        score=score,
                    )
                )

        # 4. Mark-to-market daily equity snapshot
        mtm_p = 0
        for pos in open_positions.values():
            p_idx = date_index[pos.symbol].get(d_str)
            if p_idx is not None:
                mtm_p += pos.quantity * _to_paise(all_series[pos.symbol].closes[p_idx])
            else:
                mtm_p += pos.quantity * pos.entry_price_paise
        tot_eq_p = cash_p + mtm_p
        equity_curve_p.append(tot_eq_p)
        equity_dates.append(d_str)

    trade_pnls_p = [_to_paise(t.net_pnl_inr) for t in closed_trades]
    metrics = compute_backtest_metrics(
        equity_curve_paise=equity_curve_p,
        trade_net_pnls_paise=trade_pnls_p,
        total_charges_paise=total_charges_p,
        ambiguous_exits_count=ambiguous_exits,
        trading_days=len(sorted_dates),
    )
    return BacktestResult(
        metrics=metrics,
        trades=closed_trades,
        equity_curve_dates=equity_dates,
        equity_curve_inr=[round(e / 100.0, 2) for e in equity_curve_p],
        signals_generated=signals_gen,
        orders_skipped_gap_or_risk=skipped_orders,
    )
