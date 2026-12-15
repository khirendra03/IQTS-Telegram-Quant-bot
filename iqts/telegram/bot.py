"""Private Telegram bot interface for IQTS v0.4."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from iqts.core.config import IQTSConfig
from iqts.core.heartbeat import get_heartbeat_status, record_heartbeat
from iqts.core.logging import read_recent_errors
from iqts.data.calendar import IST, is_market_open, latest_expected_trading_date, next_trading_date
from iqts.data.providers.sync_service import sync_all_market_data
from iqts.data.reader import load_daily_series
from iqts.database.backup import create_backup
from iqts.database.connection import get_connection
from iqts.engines.momentum import run_momentum_ranker
from iqts.engines.regime import assess_market_regime
from iqts.engines.intraday import run_intraday_scan
from iqts.engines.fundamentals import evaluate_fundamentals
from iqts.engines.master_ranker import run_master_ranker
from iqts.engines.news import fetch_google_news_rss, get_sentiment_summary
from iqts.engines.swing import run_swing_scan
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.portfolio.ledger import get_portfolio_summary, get_recent_journal
from iqts.risk.manager import evaluate_buy_risk
from iqts.security.auth import UserRateLimiter, is_command_allowed, record_audit_event
from iqts.universe.security_master import list_instruments, resolve_symbol

logger = logging.getLogger("iqts.telegram")


def build_main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("System Health", callback_data="menu:status"),
            InlineKeyboardButton("Portfolio & P&L", callback_data="menu:portfolio"),
        ],
        [
            InlineKeyboardButton("Swing Scanner", callback_data="menu:swing"),
            InlineKeyboardButton("Top 10 Momentum", callback_data="menu:top10"),
        ],
        [
            InlineKeyboardButton("Open Positions", callback_data="menu:positions"),
            InlineKeyboardButton("Portfolio Risk", callback_data="menu:risk"),
        ],
        [
            InlineKeyboardButton("Market Regime", callback_data="menu:regime"),
            InlineKeyboardButton("Sync Data", callback_data="menu:syncdata"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def format_status_dashboard(cfg: IQTSConfig) -> str:
    """Build the Section 13.4 operational health dashboard with live v0.4 stats."""
    db_status = "HEALTHY" if cfg.db_path.exists() else "NOT_INITIALIZED"
    symbol_count = 0
    bar_count = 0
    signal_count = 0
    open_pos = 0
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
        f"IQTS SYSTEM HEALTH (v{cfg.version})\n"
        f"Time: {now_ist}\n"
        f"Application: ONLINE (Heartbeat: {hb_status})\n"
        f"Telegram: CONNECTED\n"
        f"Database: {db_status}\n"
        f"Security Master: {symbol_count} symbols\n"
        f"Market Data: {data_status} ({bar_count} bars, latest: {latest_bar})\n"
        f"Swing & Momentum Engines: {engine_status} ({signal_count} signals)\n"
        f"Paper Broker: READY ({open_pos} open positions)\n"
        f"Live Execution: DISABLED\n"
        f"Read-Only Mode: {'ON' if cfg.read_only_mode else 'OFF'}\n"
        f"Last Backup: {last_backup}"
    )


async def _guard(
    update: Update,
    command: str,
    cfg: IQTSConfig,
    rate_limiter: UserRateLimiter | None = None,
) -> bool:
    user = update.effective_user
    user_id = user.id if user else None
    allowed, reason = is_command_allowed(command, user_id, cfg, rate_limiter=rate_limiter)
    if cfg.db_path.exists():
        record_audit_event(cfg.db_path, user_id, command, reason)
    if not allowed:
        if update.effective_message:
            if reason == "UNAUTHORIZED_USER":
                msg = "Access denied: unauthorized Telegram user."
            elif reason == "RATE_LIMITED":
                msg = "Please wait a moment before sending another command."
            else:
                msg = "Command blocked: IQTS is currently in read-only mode."
            await update.effective_message.reply_text(msg)
        return False
    return True


def create_application(cfg: IQTSConfig, log_file: Path) -> Application:
    """Construct the python-telegram-bot Application with JobQueue heartbeat and handlers."""
    app = ApplicationBuilder().token(cfg.telegram_bot_token).build()
    limiter = UserRateLimiter(cooldown_seconds=cfg.rate_limit_seconds)

    async def heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
        if cfg.db_path.exists():
            record_heartbeat(cfg.db_path, note="JOBQUEUE_OK")

    if app.job_queue is not None:
        app.job_queue.run_repeating(
            heartbeat_job,
            interval=max(60, cfg.heartbeat_interval_minutes * 60),
            first=5,
            name="iqts_heartbeat",
        )

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/start", cfg, limiter):
            return
        await update.effective_message.reply_text(
            f"Welcome to {cfg.app_name} (v{cfg.version}).\n"
            "Live execution is DISABLED. Paper trading, Risk Manager & Scanners are active.",
            reply_markup=build_main_menu(),
        )

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/help", cfg, limiter):
            return
        await update.effective_message.reply_text(
            "Available v0.4 Commands:\n"
            "/status - System health & data freshness\n"
            "/syncdata - Fetch real NSE bars (Yahoo + Google Sheet CSV)\n"
            "/regime, /swing, /momentum, /top10, /scan\n"
            "/portfolio, /positions, /pnl, /risk, /journal\n"
            "/paperbuy SYMBOL [ENTRY SL TARGET]\n"
            "/papersell SYMBOL [QTY]\n"
            "/fundamentals, /news, /sentiment, /ranker\n/calendar, /universe, /settings, /logs, /backup"
        )

    async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/status", cfg, limiter):
            return
        await update.effective_message.reply_text(await asyncio.to_thread(format_status_dashboard, cfg))

    async def syncdata_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/syncdata", cfg, limiter):
            return
        await update.effective_message.reply_text("Syncing NSE market data...")
        rep = await asyncio.to_thread(
            sync_all_market_data,
            cfg.db_path,
            holidays=cfg.holidays,
            google_sheet_csv_url=cfg.google_finance_sheet_csv_url,
        )
        await update.effective_message.reply_text(
            f"Sync Complete:\n"
            f"Yahoo Chart Bars Saved: {rep.yahoo_saved} (failed symbols: {rep.yahoo_failed})\n"
            f"Google Finance Sheet Bars Saved: {rep.google_finance_saved} (rejected: {rep.google_finance_rejected})"
        )

    async def regime_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/regime", cfg, limiter):
            return
        r = assess_market_regime(cfg.db_path)
        await update.effective_message.reply_text(
            f"MARKET REGIME: {r.regime}\n"
            f"Benchmark ({r.benchmark_symbol}): {r.benchmark_close} vs EMA200 {r.benchmark_ema200}\n"
            f"Breadth (>EMA50): {r.breadth_above_ema50_pct}% (n={r.breadth_sample_size})\n"
            f"20d Realized Vol: {r.realized_vol_20d_pct}%\n"
            f"Reason: {r.reason}"
        )

    async def swing_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/swing", cfg, limiter):
            return
        swing_cfg = cfg.strategies.get("engines", {}).get("swing_breakout_v1", {})
        regime_info, cands = run_swing_scan(
            cfg.db_path,
            strategy_cfg=swing_cfg,
            holidays=cfg.holidays,
            persist_signals=(not cfg.read_only_mode),
        )
        validated = [c for c in cands if c.status == "VALIDATED"]
        if not validated:
            await update.effective_message.reply_text(
                f"IQTS SWING SCAN (Regime: {regime_info.regime})\n"
                f"Evaluated {len(cands)} liquid stocks. No VALIDATED swing breakouts right now."
            )
            return

        summary = get_portfolio_summary(cfg.db_path, cfg.risk_policy)
        lines = [f"IQTS SWING SIGNALS ({len(validated)} validated, Regime: {regime_info.regime}):"]
        for c in validated[:5]:
            rk = evaluate_buy_risk(
                cfg.db_path,
                cfg.risk_policy,
                c.symbol,
                c.entry,
                c.stop_loss,
                summary.cash_balance,
                summary.total_equity,
            )
            qty_txt = f"Approved Qty: {rk.quantity} (INR {rk.planned_value_inr:.0f}, Risk: INR {rk.planned_risk_inr:.0f})" if rk.approved else f"Risk Blocked: {', '.join(rk.rejection_reasons)}"
            rs_txt = f"{c.rs_126_pct:+.2f}%" if c.rs_126_pct is not None else "N/A"
            lines.append(
                f"\n[{c.signal_id}] {c.symbol} ({c.exchange}) — {c.score}/100 ({c.classification})\n"
                f"Entry: INR {c.entry} | SL: INR {c.stop_loss} | Target (3R): INR {c.target}\n"
                f"RS126: {rs_txt} | RelVol: {c.rel_volume}x | DQ: {c.data_quality_score}/100\n"
                f"{qty_txt}\n"
                f"Provider: {c.provider} | Bar: {c.data_timestamp_utc[:10]}"
            )
        await update.effective_message.reply_text("\n".join(lines))

    async def momentum_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/momentum", cfg, limiter):
            return
        rep = run_momentum_ranker(cfg.db_path)
        if not rep.top_momentum:
            await update.effective_message.reply_text(
                "Insufficient bar history (>=200 daily bars required). Run /syncdata or import CSVs first."
            )
            return
        lines = ["TOP 10 MOMENTUM STOCKS (100-pt Model):"]
        for idx, r in enumerate(rep.top_momentum, start=1):
            brk = " [BRK]" if r.is_breakout else ""
            rs_txt = f"{r.rs_126_pct:+.1f}%" if r.rs_126_pct is not None else "N/A"
            lines.append(
                f"{idx}. {r.symbol} ({r.sector}) — {r.score}/100 | Close {r.close} | RS126 {rs_txt}{brk}"
            )
        if rep.sector_strength:
            lines.append("\nSECTOR STRENGTH:")
            for sec, avg_s, cnt in rep.sector_strength[:5]:
                lines.append(f"- {sec}: {avg_s}/100 ({cnt} stocks)")
        await update.effective_message.reply_text("\n".join(lines))


    async def intraday_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/intraday", cfg, limiter):
            return
        tf = context.args[0] if (context.args and context.args[0] in {"5m", "15m"}) else "5m"
        intra_cfg = cfg.strategies.get("engines", {}).get("intraday_orb_v1", {})
        cands = run_intraday_scan(cfg.db_path, timeframe=tf, strategy_cfg=intra_cfg)
        active = [c for c in cands if c.status == "RESEARCH_SIGNAL"]
        if not active:
            await update.effective_message.reply_text(
                f"IQTS INTRADAY ({tf}, RESEARCH_ONLY)\n"
                f"Evaluated {len(cands)} stocks. No active ORB/VWAP setups."
            )
            return
        lines = [f"IQTS INTRADAY ({tf}, RESEARCH_ONLY — NOT FOR ₹20K LIVE):"]
        for c in active[:5]:
            lines.append(
                f"\n{c.symbol} [{c.setup_type}] @ {c.bar_timestamp_ist}\n"
                f"Entry: INR {c.entry} | SL: INR {c.stop_loss} | Target: INR {c.target}\n"
                f"VWAP: {c.vwap} | OR: {c.or_low}-{c.or_high} | RelVol: {c.rel_volume}x"
            )
        await update.effective_message.reply_text("\n".join(lines))

    async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/scan", cfg, limiter):
            return
        swing_cfg = cfg.strategies.get("engines", {}).get("swing_breakout_v1", {})
        regime_info, cands = run_swing_scan(
            cfg.db_path,
            strategy_cfg=swing_cfg,
            holidays=cfg.holidays,
            persist_signals=(not cfg.read_only_mode),
        )
        rep = run_momentum_ranker(cfg.db_path)
        val_cnt = sum(1 for c in cands if c.status == "VALIDATED")
        top_names = ", ".join(r.symbol for r in rep.top_momentum[:5]) or "None"
        await update.effective_message.reply_text(
            f"IQTS FULL SCAN SUMMARY\n"
            f"Regime: {regime_info.regime}\n"
            f"Swing Validated: {val_cnt} / {len(cands)} evaluated\n"
            f"Top 5 Momentum: {top_names}"
        )

    async def portfolio_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/portfolio", cfg, limiter):
            return
        s = get_portfolio_summary(cfg.db_path, cfg.risk_policy)
        await update.effective_message.reply_text(
            "IQTS PAPER PORTFOLIO (CASH SWING)\n"
            f"Total Equity: INR {s.total_equity:.2f}\n"
            f"Cash Balance: INR {s.cash_balance:.2f} (Reserve: INR {s.reserved_capital:.2f})\n"
            f"Deployed: INR {s.deployed_capital:.2f} ({len(s.positions)} open positions)\n"
            f"Unrealized P&L: INR {s.unrealized_pnl:+.2f}\n"
            f"Realized P&L: INR {s.realized_pnl:+.2f}\n"
            f"Total Charges Paid: INR {s.total_charges:.2f}\n"
            f"Open Stop-Risk: INR {s.open_stop_risk:.2f}"
        )

    async def positions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/positions", cfg, limiter):
            return
        s = get_portfolio_summary(cfg.db_path, cfg.risk_policy)
        if not s.positions:
            await update.effective_message.reply_text("No open paper positions.")
            return
        lines = ["OPEN PAPER POSITIONS:"]
        for p in s.positions:
            lines.append(
                f"- {p.symbol}: {p.quantity} sh @ {p.entry_price:.2f} | Last: {p.last_price:.2f} | "
                f"SL: {p.stop_loss:.2f} | Tgt: {p.target_price:.2f} | U-PnL: INR {p.unrealized_pnl:+.2f}"
            )
        await update.effective_message.reply_text("\n".join(lines))

    async def risk_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/risk", cfg, limiter):
            return
        s = get_portfolio_summary(cfg.db_path, cfg.risk_policy)
        cap = cfg.risk_policy.get("capital_policy", {})
        max_agg = float(cap.get("max_aggregate_stop_risk_inr", 300.0))
        await update.effective_message.reply_text(
            "PORTFOLIO RISK STATUS\n"
            f"Open Positions: {len(s.positions)} / {cap.get('max_positions', 2)}\n"
            f"Open Stop-Risk: INR {s.open_stop_risk:.2f} / INR {max_agg:.2f}\n"
            f"Deployable Cash: INR {max(0.0, s.cash_balance - s.reserved_capital):.2f}"
        )

    async def journal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/journal", cfg, limiter):
            return
        trades = get_recent_journal(cfg.db_path, limit=10)
        if not trades:
            await update.effective_message.reply_text("Trading journal is empty (no closed paper trades yet).")
            return
        lines = ["RECENT PAPER TRADES:"]
        for t in trades:
            net_inr = t["net_pnl_paise"] / 100.0
            lines.append(
                f"- {t['symbol']} ({t['quantity']} sh) | Net: INR {net_inr:+.2f} ({t['r_multiple']:+.2f}R) | {t['exit_reason']}"
            )
        await update.effective_message.reply_text("\n".join(lines))

    async def paperbuy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/paperbuy", cfg, limiter):
            return
        args = context.args or []
        if len(args) < 3:
            await update.effective_message.reply_text(
                "Usage: /paperbuy SYMBOL ENTRY STOP [TARGET]\nExample: /paperbuy RELIANCE 1450 1420 1540"
            )
            return
        sym = args[0]
        try:
            entry = float(args[1])
            sl = float(args[2])
            tgt = float(args[3]) if len(args) >= 4 else round(entry + 3.0 * (entry - sl), 2)
        except ValueError:
            await update.effective_message.reply_text("Invalid numeric price arguments.")
            return
        res = await asyncio.to_thread(execute_paper_buy, cfg.db_path, cfg.risk_policy, sym, entry, sl, tgt)
        await update.effective_message.reply_text(res.message)

    async def papersell_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/papersell", cfg, limiter):
            return
        args = context.args or []
        if not args:
            await update.effective_message.reply_text("Usage: /papersell SYMBOL [PRICE] [QTY]")
            return
        sym = args[0]
        exit_px = None
        qty = None
        try:
            if len(args) >= 2:
                exit_px = float(args[1])
            if len(args) >= 3:
                qty = int(args[2])
        except ValueError:
            await update.effective_message.reply_text("Invalid numeric arguments.")
            return

        if exit_px is None:
            inst = resolve_symbol(cfg.db_path, sym)
            s = load_daily_series(cfg.db_path, inst.instrument_id, limit=5) if inst else None
            if not s:
                await update.effective_message.reply_text(
                    "Provide an exit price (e.g. /papersell RELIANCE 1500) since no latest bar is stored."
                )
                return
            exit_px = s.closes[-1]

        res = execute_paper_sell(cfg.db_path, cfg.risk_policy, sym, exit_px, quantity=qty)
        await update.effective_message.reply_text(res.message)


    async def fundamentals_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/fundamentals", cfg, limiter):
            return
        args = context.args or []
        if not args:
            await update.effective_message.reply_text("Usage: /fundamentals SYMBOL (e.g. /fundamentals RELIANCE)")
            return
        ev = evaluate_fundamentals(cfg.db_path, args[0])
        if not ev:
            await update.effective_message.reply_text(f"Unknown symbol: {args[0]}")
            return
        score_txt = f"{ev.score}/100" if ev.score is not None else "N/A (INSUFFICIENT_DATA)"
        await update.effective_message.reply_text(
            f"FUNDAMENTALS: {ev.symbol}\n"
            f"Status: {ev.status} (Completeness: {ev.data_completeness_pct}%)\n"
            f"Score: {score_txt}\n"
            f"Peter Lynch Category: {ev.lynch_category}\n"
            f"As-of: {ev.as_of_date} | Provider: {ev.provider}"
        )

    async def news_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/news", cfg, limiter):
            return
        query = " ".join(context.args) if context.args else "NSE India stocks"
        try:
            items = fetch_google_news_rss(cfg.db_path, query=query)
        except Exception as exc:
            await update.effective_message.reply_text(f"News fetch failed: {exc}")
            return
        if not items:
            await update.effective_message.reply_text("No matching news items found.")
            return
        lines = [f"IQTS NEWS INTELLIGENCE ({len(items[:5])} latest):"]
        for it in items[:5]:
            sym_tag = f"[{it.symbol}] " if it.symbol else ""
            lines.append(f"- {sym_tag}{it.headline} ({it.sentiment}, {it.category})")
        await update.effective_message.reply_text("\n".join(lines))

    async def sentiment_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/sentiment", cfg, limiter):
            return
        s = get_sentiment_summary(cfg.db_path)
        await update.effective_message.reply_text(
            f"NEWS SENTIMENT SUMMARY:\nPositive: {s['POSITIVE']} | Negative: {s['NEGATIVE']} | Neutral: {s['NEUTRAL']}"
        )

    async def ranker_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/ranker", cfg, limiter):
            return
        rows = run_master_ranker(cfg.db_path)
        if not rows:
            await update.effective_message.reply_text("No ranked stocks yet. Run /syncdata first.")
            return
        lines = ["IQTS MASTER STOCK RANKER:"]
        for i, r in enumerate(rows[:10], start=1):
            f_txt = str(r.fundamental_score) if r.fundamental_score is not None else "N/A"
            lines.append(f"{i}. {r.symbol} — Overall {r.overall_score} (Fund: {f_txt}, Tech: {r.technical_score}, {r.lynch_category})")
        await update.effective_message.reply_text("\n".join(lines))

    async def calendar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/calendar", cfg, limiter):
            return
        open_now = is_market_open(holidays=cfg.holidays)
        latest_td = latest_expected_trading_date(holidays=cfg.holidays)
        next_td = next_trading_date(holidays=cfg.holidays)
        await update.effective_message.reply_text(
            "NSE/BSE Calendar (IST):\n"
            f"Session Open Now: {'YES' if open_now else 'NO'}\n"
            f"Latest Completed Trading Day: {latest_td.isoformat()}\n"
            f"Next Trading Day: {next_td.isoformat()}"
        )

    async def universe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/universe", cfg, limiter):
            return
        items = list_instruments(cfg.db_path, liquid_only=True)
        preview = ", ".join(i.nse_symbol or i.instrument_id for i in items[:15])
        await update.effective_message.reply_text(
            f"Security Master (Liquid Universe): {len(items)} active instruments\n"
            f"Sample: {preview or 'None'}"
        )

    async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/settings", cfg, limiter):
            return
        cap = cfg.risk_policy.get("capital_policy", {})
        await update.effective_message.reply_text(
            "IQTS Active Policy:\n"
            f"Starting Capital: INR {cap.get('starting_capital_inr', 20000)}\n"
            f"Max Positions: {cap.get('max_positions', 2)}\n"
            f"Max Allocation/Pos: INR {cap.get('max_position_allocation_inr', 9000)}\n"
            f"Risk/Trade: {cap.get('risk_per_trade_pct', 0.75)}% (Max INR {cap.get('max_risk_per_trade_inr', 150)})\n"
            f"Aggregate Risk Cap: {cap.get('aggregate_stop_risk_cap_pct', 1.5)}%\n"
            "Live Execution: DISABLED"
        )

    async def logs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/logs", cfg, limiter):
            return
        errs = read_recent_errors(log_file, max_lines=15)
        text = "\n".join(errs) if errs else "No recent warnings or errors."
        await update.effective_message.reply_text(text)

    async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/backup", cfg, limiter):
            return
        res = create_backup(
            cfg.db_path,
            cfg.backup_dir,
            cfg.android_backup_dir,
            max_local_backups=cfg.max_local_backups,
            max_android_backups=cfg.max_android_backups,
        )
        await update.effective_message.reply_text(
            f"Backup created: {res.backup_path.name}\n"
            f"Size: {res.size_bytes} bytes\n"
            f"SHA-256: {res.sha256[:16]}..."
        )

    async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query:
            return
        await query.answer()
        data = query.data or ""
        dispatch = {
            "menu:status": status_cmd,
            "menu:portfolio": portfolio_cmd,
            "menu:positions": positions_cmd,
            "menu:risk": risk_cmd,
            "menu:regime": regime_cmd,
            "menu:swing": swing_cmd,
            "menu:top10": momentum_cmd,
            "menu:syncdata": syncdata_cmd,
            "menu:calendar": calendar_cmd,
            "menu:universe": universe_cmd,
            "menu:backup": backup_cmd,
        }
        if data in dispatch:
            await dispatch[data](update, context)
        elif data.startswith("planned:"):
            if await _guard(update, f"cb:{data}", cfg, limiter):
                await query.message.reply_text("This module is scheduled for v0.5+.")

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("health", status_cmd))
    app.add_handler(CommandHandler("syncdata", syncdata_cmd))
    app.add_handler(CommandHandler("regime", regime_cmd))
    app.add_handler(CommandHandler("swing", swing_cmd))
    app.add_handler(CommandHandler("intraday", intraday_cmd))
    app.add_handler(CommandHandler("momentum", momentum_cmd))
    app.add_handler(CommandHandler("top10", momentum_cmd))
    app.add_handler(CommandHandler("scan", scan_cmd))
    app.add_handler(CommandHandler("portfolio", portfolio_cmd))
    app.add_handler(CommandHandler("pnl", portfolio_cmd))
    app.add_handler(CommandHandler("positions", positions_cmd))
    app.add_handler(CommandHandler("risk", risk_cmd))
    app.add_handler(CommandHandler("journal", journal_cmd))
    app.add_handler(CommandHandler("paperbuy", paperbuy_cmd))
    app.add_handler(CommandHandler("papersell", papersell_cmd))
    app.add_handler(CommandHandler("calendar", calendar_cmd))
    app.add_handler(CommandHandler("universe", universe_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(CommandHandler("fundamentals", fundamentals_cmd))
    app.add_handler(CommandHandler("news", news_cmd))
    app.add_handler(CommandHandler("sentiment", sentiment_cmd))
    app.add_handler(CommandHandler("ranker", ranker_cmd))
    app.add_handler(CallbackQueryHandler(menu_callback))

    return app
