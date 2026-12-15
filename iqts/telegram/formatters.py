"""Beautified mobile-first HTML formatters for IQTS Telegram bot outputs and dashboard."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

from iqts.backtest.metrics import BacktestMetrics
from iqts.backtest.walk_forward import WalkForwardWindow
from iqts.core.config import IQTSConfig
from iqts.core.heartbeat import get_heartbeat_status
from iqts.data.calendar import IST
from iqts.data.providers.nse_fo import FoAnalyticsReport
from iqts.database.connection import get_connection
from iqts.engines.alerts import PriceAlert, WatchlistEntry
from iqts.engines.breadth import MarketBreadthReport
from iqts.engines.fundamentals import FundamentalEvaluation
from iqts.engines.intraday import IntradayCandidate
from iqts.engines.master_ranker import MasterRankRow
from iqts.engines.momentum import MomentumReport
from iqts.engines.news import ClassifiedNews
from iqts.engines.regime import RegimeAssessment
from iqts.engines.swing import SwingCandidate
from iqts.portfolio.ledger import PortfolioSummary


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=False)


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
    badge = "🟢" if reg.regime == "BULLISH" else ("🔴" if reg.regime == "BEARISH" else "🟡")
    close_txt = f"{reg.benchmark_close:,.2f}" if reg.benchmark_close is not None else "N/A"
    ema_txt = f"{reg.benchmark_ema200:,.2f}" if reg.benchmark_ema200 is not None else "N/A"
    breadth_txt = f"{reg.breadth_above_ema50_pct:.1f}%" if reg.breadth_above_ema50_pct is not None else "N/A"
    vol_txt = f"{reg.realized_vol_20d_pct:.1f}%" if reg.realized_vol_20d_pct is not None else "N/A"
    return (
        f"{badge} <b>MARKET REGIME: {_esc(reg.regime)}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>{_esc(reg.benchmark_symbol)}</b>: <code>{close_txt}</code>  |  EMA200: <code>{ema_txt}</code>\n"
        f"• <b>Breadth (&gt;EMA50)</b>: <code>{breadth_txt}</code> (n={reg.breadth_sample_size})\n"
        f"• <b>20d Realized Vol</b>: <code>{vol_txt}</code>\n"
        f"• <b>Note</b>: {_esc(reg.reason)}"
    )


def format_momentum_text(report: MomentumReport) -> str:
    if not report.top_momentum:
        return "⚠️ No eligible data for momentum ranking. Run /syncdata or /importudiff."
    lines = ["🚀 <b>TOP 10 MOMENTUM RANKING</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for idx, item in enumerate(report.top_momentum[:10], start=1):
        rs_txt = f"{item.rs_126_pct:+.1f}%" if item.rs_126_pct is not None else "N/A"
        brk = " 🔥" if item.is_breakout else ""
        lines.append(
            f"\n<b>#{idx} {_esc(item.symbol)}</b>{brk}  <i>({_esc(item.sector)})</i>\n"
            f"   Score: <code>{item.score}/100</code>  |  Close: <code>₹{item.close:,.2f}</code>\n"
            f"   RS126: <code>{rs_txt}</code>  |  6M: <code>{item.ret_126d_pct:+.1f}%</code>  |  RSI: <code>{item.rsi14:.1f}</code>"
        )
    return "\n".join(lines)


def format_scan_text(reg: RegimeAssessment, cands: list[SwingCandidate], report: MomentumReport) -> str:
    valid = [c for c in cands if c.status == "VALIDATED"]
    badge = "🟢" if reg.regime == "BULLISH" else ("🔴" if reg.regime == "BEARISH" else "🟡")
    lines = [
        "🔎 <b>FULL SCAN SUMMARY</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"{badge} <b>Regime</b>: <code>{_esc(reg.regime)}</code>",
        f"📊 <b>Swing Validated</b>: <code>{len(valid)}/{len(cands)}</code>",
    ]
    if valid:
        lines.append("\n<b>Validated Setups:</b>")
        for c in valid[:5]:
            lines.append(
                f"• <b>{_esc(c.symbol)}</b> ({_esc(c.exchange)}) — Score <code>{c.score}/100</code>\n"
                f"  Entry <code>₹{c.entry:,.2f}</code> | SL <code>₹{c.stop_loss:,.2f}</code> | Tgt <code>₹{c.target:,.2f}</code>"
            )
    if report.top_momentum:
        top_names = ", ".join(f"<b>{_esc(r.symbol)}</b>" for r in report.top_momentum[:5])
        lines.append(f"\n🚀 <b>Top 5 Momentum</b>: {top_names}")
    return "\n".join(lines)


def format_portfolio_text(p: PortfolioSummary) -> str:
    risk_pct = (p.open_stop_risk / p.total_equity * 100.0) if p.total_equity > 0 else 0.0
    return (
        "💼 <b>PAPER PORTFOLIO (CASH_SWING)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Total Equity</b>: <code>₹{p.total_equity:,.2f}</code>\n"
        f"• <b>Cash Balance</b>: <code>₹{p.cash_balance:,.2f}</code> (Reserve: <code>₹{p.reserved_capital:,.2f}</code>)\n"
        f"• <b>Deployed</b>: <code>₹{p.deployed_capital:,.2f}</code>\n"
        f"• <b>Unrealized P&amp;L</b>: <code>₹{p.unrealized_pnl:+,.2f}</code>\n"
        f"• <b>Realized P&amp;L</b>: <code>₹{p.realized_pnl:+,.2f}</code>\n"
        f"• <b>Charges Paid</b>: <code>₹{p.total_charges:,.2f}</code>\n"
        f"• <b>Open Positions</b>: <code>{len(p.positions)}</code>  |  Stop Risk: <code>₹{p.open_stop_risk:,.2f} ({risk_pct:.2f}%)</code>"
    )


def format_positions_text(p: PortfolioSummary) -> str:
    if not p.positions:
        return "📭 No open paper positions."
    lines = ["📌 <b>OPEN PAPER POSITIONS</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for pos in p.positions:
        pnl_icon = "🟢" if pos.unrealized_pnl >= 0 else "🔴"
        lines.append(
            f"\n{pnl_icon} <b>{_esc(pos.symbol)}</b> — <code>{pos.quantity} sh</code>\n"
            f"   Entry: <code>₹{pos.entry_price:,.2f}</code>  |  LTP: <code>₹{pos.last_price:,.2f}</code>\n"
            f"   Unrl P&amp;L: <code>₹{pos.unrealized_pnl:+,.2f}</code>\n"
            f"   SL: <code>₹{pos.stop_loss:,.2f}</code>  |  Tgt: <code>₹{pos.target_price:,.2f}</code>"
        )
    return "\n".join(lines)


def format_risk_text(p: PortfolioSummary, risk_policy: dict[str, Any]) -> str:
    cap = risk_policy.get("capital_policy", {})
    risk_pct = (p.open_stop_risk / p.total_equity * 100.0) if p.total_equity > 0 else 0.0
    held = ", ".join(f"<b>{_esc(pos.symbol)}</b>" for pos in p.positions) if p.positions else "None"
    return (
        "🛡️ <b>PORTFOLIO RISK REPORT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Open Positions</b>: <code>{len(p.positions)}/{cap.get('max_positions', 2)}</code>\n"
        f"• <b>Open Stop Risk</b>: <code>₹{p.open_stop_risk:,.2f} ({risk_pct:.2f}% / max {cap.get('aggregate_stop_risk_cap_pct', 1.5)}%)</code>\n"
        f"• <b>Active Holdings</b>: {held}"
    )


def format_ranker_text(rows: list[MasterRankRow]) -> str:
    if not rows:
        return "⚠️ No ranked stocks yet. Run /syncdata first."
    lines = ["🏆 <b>MASTER MULTI-FACTOR RANKER (Top 10)</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for idx, r in enumerate(rows[:10], start=1):
        f_txt = str(r.fundamental_score) if r.fundamental_score is not None else "N/A"
        lines.append(
            f"\n<b>#{idx} {_esc(r.symbol)}</b>  <i>[{_esc(r.lynch_category)}]</i>\n"
            f"   Overall: <code>{r.overall_score:.1f}/100</code>  |  Tech: <code>{r.technical_score}</code>  |  Fund: <code>{f_txt}</code>"
        )
    return "\n".join(lines)


def format_journal_text(trades: list[dict[str, Any]]) -> str:
    if not trades:
        return "📒 No closed paper trades in journal yet."
    lines = ["📒 <b>RECENT PAPER TRADE JOURNAL</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for t in trades:
        net = float(t["net_pnl_paise"]) / 100.0
        icon = "🟢" if net >= 0 else "🔴"
        lines.append(
            f"\n{icon} <b>{_esc(t['symbol'])}</b> (<code>{t['quantity']} sh</code>)\n"
            f"   Entry: <code>₹{t['entry_price_paise']/100:,.2f}</code> → Exit: <code>₹{t['exit_price_paise']/100:,.2f}</code>\n"
            f"   Net P&amp;L: <code>₹{net:+,.2f}</code> (<code>{t['r_multiple']:+.2f}R</code>)"
        )
    return "\n".join(lines)


def format_backtest_text(m: BacktestMetrics) -> str:
    return (
        "📈 <b>PORTFOLIO BACKTEST REPORT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Capital</b>: <code>₹{m.starting_capital_inr:,.2f}</code> → <code>₹{m.final_equity_inr:,.2f}</code> (<code>{m.total_return_pct:+.2f}%</code>)\n"
        f"• <b>CAGR</b>: <code>{m.cagr_pct:+.2f}%</code>  |  <b>MaxDD</b>: <code>{m.max_drawdown_pct:.2f}%</code>\n"
        f"• <b>Sharpe</b>: <code>{m.sharpe_ratio:.2f}</code>  |  <b>Sortino</b>: <code>{m.sortino_ratio:.2f}</code>  |  <b>Calmar</b>: <code>{m.calmar_ratio:.2f}</code>\n"
        f"• <b>Trades</b>: <code>{m.total_trades}</code>  |  <b>WinRate</b>: <code>{m.win_rate_pct:.1f}%</code>  |  <b>PF</b>: <code>{m.profit_factor:.2f}</code>\n"
        f"• <b>Expectancy</b>: <code>₹{m.expectancy_inr:+,.2f}</code>  |  <b>Charges</b>: <code>₹{m.total_charges_inr:,.2f}</code>\n"
        f"• <b>Ambiguous Exits</b>: <code>{m.ambiguous_exits_count}</code>"
    )


def format_walkforward_text(windows: list[WalkForwardWindow]) -> str:
    if not windows:
        return "⚠️ Insufficient history for walk-forward validation. Import more historical bars first."
    lines = [f"🔁 <b>WALK-FORWARD VALIDATION ({len(windows)} OOS Windows)</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for w in windows:
        icon = "🟢" if w.test_metrics.total_return_pct >= 0 else "🔴"
        lines.append(
            f"\n{icon} <b>Window {w.window_index}</b> [<code>{w.test_start}</code> → <code>{w.test_end}</code>]\n"
            f"   OOS Ret: <code>{w.test_metrics.total_return_pct:+.2f}%</code>  |  MaxDD: <code>{w.test_metrics.max_drawdown_pct:.2f}%</code>  |  Trades: <code>{w.test_metrics.total_trades}</code>\n"
            f"   Train Ret: <code>{w.train_metrics.total_return_pct:+.2f}%</code>"
        )
    return "\n".join(lines)


def format_breadth_text(rep: MarketBreadthReport) -> str:
    if rep.sample_size == 0:
        return "⚠️ No eligible equity bars for breadth calculation. Run /syncdata or /importudiff."
    lines = [
        f"📊 <b>MARKET BREADTH</b> (n={rep.sample_size})",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Adv / Dec / Unch</b>: <code>{rep.advances} / {rep.declines} / {rep.unchanged}</code>",
        f"• <b>&gt;EMA20 / 50 / 200</b>: <code>{rep.pct_above_ema20:.1f}% / {rep.pct_above_ema50:.1f}% / {rep.pct_above_ema200:.1f}%</code>",
        f"• <b>52W Highs / Lows</b>: <code>{rep.highs_52w} / {rep.lows_52w}</code>",
    ]
    if rep.sectors:
        lines.append("\n<b>Sector Rotation (20d):</b>")
        for s in rep.sectors[:5]:
            lines.append(
                f"• <b>{_esc(s.sector)}</b> ({s.stock_count}): <code>{s.avg_20d_ret_pct:+.2f}%</code> | &gt;EMA50 <code>{s.above_ema50_pct:.0f}%</code>"
            )
    return "\n".join(lines)


def format_fo_text(rep: FoAnalyticsReport | None, symbol: str) -> str:
    if not rep:
        return f"⚠️ No NSE F&amp;O Bhavcopy data found for <b>{_esc(symbol.upper())}</b>. Import via /importfo &lt;zip_path&gt;."
    pcr_txt = f"{rep.pcr_oi:.2f}" if rep.pcr_oi is not None else "N/A"
    mp_txt = f"{rep.max_pain_strike:,.0f}" if rep.max_pain_strike is not None else "N/A"
    call_txt = f"{rep.top_call_oi_strike:,.0f}" if rep.top_call_oi_strike is not None else "N/A"
    put_txt = f"{rep.top_put_oi_strike:,.0f}" if rep.top_put_oi_strike is not None else "N/A"
    return (
        f"📉 <b>F&amp;O RESEARCH: {_esc(rep.symbol)}</b>  <i>({_esc(rep.eligibility)})</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>Trade Date</b>: <code>{rep.trade_date}</code>  |  <b>Expiry</b>: <code>{rep.nearest_expiry}</code>\n"
        f"• <b>PCR (OI)</b>: <code>{pcr_txt}</code>  |  <b>Max Pain</b>: <code>{mp_txt}</code>\n"
        f"• <b>Call OI</b>: <code>{rep.total_call_oi:,}</code> (Top Wall: <code>{call_txt}</code>)\n"
        f"• <b>Put OI</b>: <code>{rep.total_put_oi:,}</code> (Top Wall: <code>{put_txt}</code>)\n"
        f"• <b>Futures OI</b>: <code>{rep.futures_oi:,}</code> (Chg: <code>{rep.futures_oi_change:+,}</code>)"
    )


def format_fundamentals_text(ev: FundamentalEvaluation) -> str:
    score_txt = f"{ev.score}/100" if ev.score is not None else "N/A (INSUFFICIENT_DATA)"
    return (
        f"🧾 <b>FUNDAMENTALS: {_esc(ev.symbol)}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• <b>As Of</b>: <code>{ev.as_of_date}</code>  |  <b>Status</b>: <code>{_esc(ev.status)}</code>\n"
        f"• <b>Score</b>: <code>{score_txt}</code>  |  <b>Completeness</b>: <code>{ev.data_completeness_pct}%</code>\n"
        f"• <b>Lynch Class</b>: <code>{_esc(ev.lynch_category)}</code>  |  <b>Provider</b>: <code>{_esc(ev.provider)}</code>"
    )


def format_news_text(items: list[ClassifiedNews]) -> str:
    if not items:
        return "📰 No RSS news items fetched."
    lines = [f"📰 <b>LATEST RSS NEWS</b> ({len(items)} items)", "━━━━━━━━━━━━━━━━━━━━"]
    for it in items[:5]:
        icon = "🟢" if it.sentiment == "POSITIVE" else ("🔴" if it.sentiment == "NEGATIVE" else "⚪")
        sym_lbl = _esc(it.symbol or "MARKET")
        lines.append(
            f"\n{icon} <b>{sym_lbl}</b> [<code>{_esc(it.sentiment)}</code>]\n"
            f"   {_esc(it.headline[:110])}"
        )
    return "\n".join(lines)


def format_intraday_text(sigs: list[IntradayCandidate], total_scanned: int, tf: str) -> str:
    if not sigs:
        return f"⚡ <b>INTRADAY ({_esc(tf)}, RESEARCH_ONLY)</b>: 0 active setups ({total_scanned} scanned)."
    lines = [f"⚡ <b>INTRADAY ORB/VWAP ({_esc(tf)}, RESEARCH_ONLY)</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for c in sigs[:5]:
        lines.append(
            f"\n• <b>{_esc(c.symbol)}</b> [<code>{_esc(c.setup_type)}</code>]\n"
            f"  Entry: <code>₹{c.entry:,.2f}</code>  |  SL: <code>₹{c.stop_loss:,.2f}</code>  |  Tgt: <code>₹{c.target:,.2f}</code>\n"
            f"  VWAP: <code>₹{c.vwap:,.2f}</code>  |  RelVol: <code>{c.rel_volume}x</code>"
        )
    return "\n".join(lines)


def format_watchlist_text(entries: list[WatchlistEntry]) -> str:
    if not entries:
        return "👀 Your watchlist is empty. Add a stock with /watch RELIANCE."
    lines = [f"👀 <b>WATCHLIST ({len(entries)})</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for e in entries:
        px = f"₹{e.last_close:,.2f}" if e.last_close is not None else "N/A"
        note = f" — <i>{_esc(e.note)}</i>" if e.note else ""
        lines.append(f"\n• <b>{_esc(e.symbol)}</b>  |  LTP: <code>{px}</code>{note}")
    return "\n".join(lines)


def format_alerts_text(alerts: list[PriceAlert]) -> str:
    if not alerts:
        return "🔔 No active price alerts. Set one with /alert RELIANCE ABOVE 2600."
    lines = [f"🔔 <b>ACTIVE PRICE ALERTS ({len(alerts)})</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for a in alerts:
        lines.append(
            f"\n• <b>{_esc(a.symbol)}</b> {a.condition} <code>₹{a.target_price:,.2f}</code>\n"
            f"  ID: <code>{_esc(a.alert_id)}</code>"
        )
    return "\n".join(lines)
