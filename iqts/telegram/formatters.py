"""Pure text formatters for IQTS Telegram bot command outputs."""

from __future__ import annotations

from typing import Any

from iqts.engines.master_ranker import MasterRankRow
from iqts.engines.momentum import MomentumReport
from iqts.engines.regime import RegimeAssessment
from iqts.engines.swing import SwingCandidate
from iqts.portfolio.ledger import PortfolioSummary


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
