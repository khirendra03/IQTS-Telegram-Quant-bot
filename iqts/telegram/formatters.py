"""Pure text formatters for IQTS Telegram bot command outputs and read-only dashboard."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from iqts.backtest.walk_forward import WalkForwardWindow
from iqts.core.config import IQTSConfig
from iqts.core.heartbeat import get_heartbeat_status
from iqts.data.calendar import IST
from iqts.data.providers.nse_fo import FoAnalyticsReport
from iqts.database.connection import get_connection
from iqts.engines.breadth import MarketBreadthReport
from iqts.engines.master_ranker import MasterRankRow
from iqts.engines.momentum import MomentumReport
from iqts.engines.regime import RegimeAssessment
from iqts.engines.swing import SwingCandidate
from iqts.portfolio.ledger import PortfolioSummary


def format_status_dashboard(cfg: IQTSConfig) -> str:
    """Build operational status dashboard with live stats."""
    db_status = "HEALTHY" if cfg.db_path.exists() else "NOT_INITIALIZED"
    symbol_count = bar_count = signal_count = open_pos = 0
    latest_bar = "None"
    hb_status, _ = get_heartbeat_status(cfg.db_path)

    if db_status == "HEALTHY":
        try:
            conn = get_connection(cfg.db_path)
            symbol_count = int(conn.execute("SELECT COUNT(*) FROM symbols;").fetchone()[0])
            bar_count = int(conn.execute("SELECT COUNT(*) FROM market_bars;").fetchone()[0])
            signal_count = int(conn.execute("SELECT COUNT(*) FROM signals;").fetchone()[0])
            open_pos = int(conn.execute("SELECT COUNT(*) FROM positions WHERE status = 'OPEN';").fetchone()[0])
            row = conn.execute("SELECT MAX(market_timestamp_utc) AS mx FROM market_bars;").fetchone()
            if row and row["mx"]:
                latest_bar = str(row["mx"])[:10]
            conn.close()
        except Exception:
            db_status = "ERROR"

    last_backup = "None"
    if cfg.backup_dir.exists():
        backups = sorted(cfg.backup_dir.glob("iqts_backup_*.db"))
        if backups:
            last_backup = backups[-1].name

    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(cfg.timezone)
    except Exception:
        tz = IST
    now_ist = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S IST")
    data_status = "READY" if bar_count > 0 else "IMPORT_REQUIRED"
    engine_status = "READY" if bar_count > 0 else "DATA_REQUIRED"

    return (
        f"IQTS SYSTEM STATUS (v{cfg.version})\n"
        f"Time: {now_ist}\n"
        f"Application: ONLINE (Heartbeat: {hb_status})\n"
        f"Database: {db_status} | Security Master: {symbol_count} symbols\n"
        f"Market Data: {data_status} ({bar_count} bars, latest: {latest_bar})\n"
        f"Engines: {engine_status} ({signal_count} signals)\n"
        f"Paper Broker: READY ({open_pos} open positions) | Live Execution: DISABLED\n"
        f"Read-Only Mode: {'ON' if cfg.read_only_mode else 'OFF'}\n"
        f"Last Backup: {last_backup}"
    )


def format_regime_text(reg: RegimeAssessment) -> str:
    close_txt = f"{reg.benchmark_close:.2f}" if reg.benchmark_close is not None else "N/A"
    ema_txt = f"{reg.benchmark_ema200:.2f}" if reg.benchmark_ema200 is not None else "N/A"
    breadth_txt = f"{reg.breadth_above_ema50_pct:.1f}%" if reg.breadth_above_ema50_pct is not None else "N/A"
    vol_txt = f"{reg.realized_vol_20d_pct:.1f}%" if reg.realized_vol_20d_pct is not None else "N/A"
    return (
        f"MARKET REGIME: {reg.regime}\n"
        f"{reg.benchmark_symbol} Close: {close_txt} | EMA200: {ema_txt}\n"
        f"Breadth (>EMA50): {breadth_txt} (n={reg.breadth_sample_size})\n"
        f"Realized Vol (20d): {vol_txt} | Reason: {reg.reason}"
    )


def format_momentum_text(report: MomentumReport) -> str:
    if not report.top_momentum:
        return "No eligible data for momentum ranking. Run /syncdata or /importudiff."
    lines = ["TOP 10 MOMENTUM RANKING:"]
    for idx, item in enumerate(report.top_momentum[:10], start=1):
        rs_txt = f"{item.rs_126_pct:+.1f}%" if item.rs_126_pct is not None else "N/A"
        lines.append(
            f"#{idx} {item.symbol} ({item.sector}) - {item.score}/100 | "
            f"RS126: {rs_txt} | 6m: {item.ret_126d_pct:+.1f}%"
        )
    return "\n".join(lines)


def format_scan_text(reg: RegimeAssessment, cands: list[SwingCandidate], report: MomentumReport) -> str:
    valid = [c for c in cands if c.status == "VALIDATED"]
    top_names = ", ".join(r.symbol for r in report.top_momentum[:5]) if report.top_momentum else "None"
    return (
        f"FULL SCAN SUMMARY:\nRegime: {reg.regime}\n"
        f"Swing Validated: {len(valid)}/{len(cands)}\nTop 5 Momentum: {top_names}"
    )


def format_portfolio_text(p: PortfolioSummary) -> str:
    risk_pct = (p.open_stop_risk / p.total_equity * 100.0) if p.total_equity > 0 else 0.0
    return (
        f"PAPER PORTFOLIO (CASH_SWING)\n"
        f"Total Equity: INR {p.total_equity:.2f}\n"
        f"Cash Balance: INR {p.cash_balance:.2f} (Reserve: INR {p.reserved_capital:.2f})\n"
        f"Deployed Capital: INR {p.deployed_capital:.2f}\n"
        f"Unrealized P&L: INR {p.unrealized_pnl:+.2f}\n"
        f"Realized P&L: INR {p.realized_pnl:+.2f}\n"
        f"Total Charges Paid: INR {p.total_charges:.2f}\n"
        f"Open Positions: {len(p.positions)} | Open Stop Risk: INR {p.open_stop_risk:.2f} ({risk_pct:.2f}%)"
    )


def format_positions_text(p: PortfolioSummary) -> str:
    if not p.positions:
        return "No open paper positions."
    lines = ["OPEN PAPER POSITIONS:"]
    for pos in p.positions:
        lines.append(
            f"{pos.symbol}: {pos.quantity} sh @ INR {pos.entry_price:.2f} | "
            f"LTP INR {pos.last_price:.2f} | Unrl P&L INR {pos.unrealized_pnl:+.2f} | "
            f"SL {pos.stop_loss:.2f} / Tgt {pos.target_price:.2f}"
        )
    return "\n".join(lines)


def format_risk_text(p: PortfolioSummary, risk_policy: dict[str, Any]) -> str:
    cap = risk_policy.get("capital_policy", {})
    risk_pct = (p.open_stop_risk / p.total_equity * 100.0) if p.total_equity > 0 else 0.0
    held = ", ".join(pos.symbol for pos in p.positions) if p.positions else "None"
    return (
        f"PORTFOLIO RISK REPORT:\n"
        f"Open Positions: {len(p.positions)}/{cap.get('max_positions', 2)}\n"
        f"Open Stop Risk: INR {p.open_stop_risk:.2f} ({risk_pct:.2f}% / max {cap.get('aggregate_stop_risk_cap_pct', 1.5)}%)\n"
        f"Active Holdings: {held}"
    )


def format_ranker_text(rows: list[MasterRankRow]) -> str:
    if not rows:
        return "No ranked stocks yet. Run /syncdata first."
    lines = ["MASTER MULTI-FACTOR RANKER (Top 10):"]
    for idx, r in enumerate(rows[:10], start=1):
        f_txt = str(r.fundamental_score) if r.fundamental_score is not None else "N/A"
        lines.append(
            f"#{idx} {r.symbol} -> {r.overall_score:.1f}/100 | "
            f"Tech:{r.technical_score} Fund:{f_txt} | {r.lynch_category}"
        )
    return "\n".join(lines)


def format_walkforward_text(windows: list[WalkForwardWindow]) -> str:
    if not windows:
        return "Insufficient history for walk-forward validation. Import more historical bars first."
    lines = [f"WALK-FORWARD VALIDATION ({len(windows)} OOS windows):"]
    for w in windows:
        lines.append(
            f"W{w.window_index} [{w.test_start}..{w.test_end}]: "
            f"Ret {w.test_metrics.total_return_pct:+.2f}% | MaxDD {w.test_metrics.max_drawdown_pct:.2f}% | "
            f"Trades {w.test_metrics.total_trades} (Train Ret {w.train_metrics.total_return_pct:+.2f}%)"
        )
    return "\n".join(lines)


def format_breadth_text(rep: MarketBreadthReport) -> str:
    if rep.sample_size == 0:
        return "No eligible equity bars for breadth calculation. Run /syncdata or /importudiff."
    lines = [
        f"MARKET BREADTH (n={rep.sample_size} active equities):",
        f"Adv/Dec/Unch: {rep.advances} / {rep.declines} / {rep.unchanged}",
        f">EMA20: {rep.pct_above_ema20:.1f}% | >EMA50: {rep.pct_above_ema50:.1f}% | >EMA200: {rep.pct_above_ema200:.1f}%",
        f"52W Highs: {rep.highs_52w} | 52W Lows: {rep.lows_52w}",
    ]
    if rep.sectors:
        lines.append("Sector Rotation (20d):")
        for s in rep.sectors[:5]:
            lines.append(f"  {s.sector} ({s.stock_count}): {s.avg_20d_ret_pct:+.2f}% | >EMA50 {s.above_ema50_pct:.0f}%")
    return "\n".join(lines)


def format_fo_text(rep: FoAnalyticsReport | None, symbol: str) -> str:
    if not rep:
        return f"No NSE F&O Bhavcopy data found for {symbol.upper()}. Import via /importfo <zip_path>."
    pcr_txt = f"{rep.pcr_oi:.2f}" if rep.pcr_oi is not None else "N/A"
    mp_txt = f"{rep.max_pain_strike:.0f}" if rep.max_pain_strike is not None else "N/A"
    call_txt = f"{rep.top_call_oi_strike:.0f}" if rep.top_call_oi_strike is not None else "N/A"
    put_txt = f"{rep.top_put_oi_strike:.0f}" if rep.top_put_oi_strike is not None else "N/A"
    return (
        f"F&O RESEARCH ({rep.symbol} | {rep.trade_date} | Exp {rep.nearest_expiry} | {rep.eligibility}):\n"
        f"PCR (OI): {pcr_txt} | Max Pain: {mp_txt}\n"
        f"Call OI: {rep.total_call_oi:,} (Top Wall: {call_txt}) | Put OI: {rep.total_put_oi:,} (Top Wall: {put_txt})\n"
        f"Futures OI: {rep.futures_oi:,} (Chg: {rep.futures_oi_change:+,})"
    )
