"""Telegram bot command handlers, authorization, rate limiting, and UI callbacks (v1.1.0)."""

from __future__ import annotations

import asyncio
import html
import io
import logging
from datetime import datetime, time
from pathlib import Path

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from iqts.backtest.engine import run_portfolio_backtest
from iqts.backtest.walk_forward import run_walk_forward
from iqts.core.contracts import transition_signal_status
from iqts.core.config import IQTSConfig
from iqts.core.heartbeat import get_heartbeat_status, record_heartbeat
from iqts.core.logging import read_recent_errors
from iqts.core.scheduler import (
    acquire_job_lock,
    complete_job_run,
    format_health_report,
    should_run_market_job,
)
from iqts.data.calendar import IST, is_market_open, latest_expected_trading_date, next_trading_date
from iqts.data.providers.bse_bhavcopy import import_bse_bhavcopy
from iqts.data.providers.nse_fo import analyze_fo_symbol, import_nse_fo_udiff_zip
from iqts.data.providers.nse_udiff import import_nse_udiff_zip
from iqts.data.providers.sync_service import sync_all_market_data
from iqts.data.reader import load_daily_series
from iqts.database.backup import create_backup
from iqts.database.connection import get_connection
from iqts.engines.alerts import (
    add_watch,
    cancel_price_alert,
    create_price_alert,
    evaluate_active_alerts,
    list_price_alerts,
    list_watchlist,
    remove_watch,
)
from iqts.engines.breadth import compute_market_breadth
from iqts.engines.fundamentals import evaluate_fundamentals
from iqts.engines.intraday import run_intraday_scan
from iqts.engines.master_ranker import run_master_ranker
from iqts.engines.momentum import run_momentum_ranker
from iqts.engines.news import fetch_google_news_rss, get_sentiment_summary
from iqts.engines.regime import assess_market_regime
from iqts.engines.swing import run_swing_scan
from iqts.execution.paper_broker import execute_paper_buy, execute_paper_sell
from iqts.portfolio.ledger import get_portfolio_summary, get_recent_journal
from iqts.portfolio.monitor import evaluate_open_paper_positions_eod
from iqts.portfolio.snapshots import export_journal_csv_bytes, record_equity_snapshot
from iqts.security.auth import UserRateLimiter, is_command_allowed, record_audit_event
from iqts.telegram.formatters import (
    format_momentum_text,
    format_portfolio_text,
    format_positions_text,
    format_ranker_text,
    format_regime_text,
    format_risk_text,
    format_breadth_text,
    format_fo_text,
    format_scan_text,
    format_status_dashboard,
    format_alerts_text,
    format_backtest_text,
    format_fundamentals_text,
    format_intraday_text,
    format_journal_text,
    format_news_text,
    format_walkforward_text,
    format_watchlist_text,
)
from iqts.universe.security_master import list_instruments, resolve_symbol, resolve_symbol_with_exchange

logger = logging.getLogger("iqts.telegram")
PAGE_SIZE = 5


def build_main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("System Health", callback_data="menu:health"),
            InlineKeyboardButton("Portfolio & P&L", callback_data="menu:portfolio"),
        ],
        [
            InlineKeyboardButton("Swing Scanner", callback_data="menu:swing"),
            InlineKeyboardButton("Top 10 Momentum", callback_data="menu:top10"),
        ],
        [
            InlineKeyboardButton("Master Ranker", callback_data="menu:ranker"),
            InlineKeyboardButton("Portfolio Risk", callback_data="menu:risk"),
        ],
        [
            InlineKeyboardButton("Market Regime", callback_data="menu:regime"),
            InlineKeyboardButton("Sync Data", callback_data="menu:syncdata"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def build_paginated_keyboard(
    view: str,
    offset: int,
    total: int,
    item_buttons: list[tuple[str, str]] | None = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if item_buttons:
        for label, cb in item_buttons:
            rows.append([InlineKeyboardButton(label, callback_data=cb)])
    nav: list[InlineKeyboardButton] = []
    if offset > 0:
        nav.append(InlineKeyboardButton("Prev", callback_data=f"page:{view}:{max(0, offset - PAGE_SIZE)}"))
    if offset + PAGE_SIZE < total:
        nav.append(InlineKeyboardButton("Next", callback_data=f"page:{view}:{offset + PAGE_SIZE}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows) if rows else build_main_menu()


async def _reply_html(message, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except Exception:
        await message.reply_text(text, reply_markup=reply_markup)


async def _edit_html(query, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except Exception:
        await query.edit_message_text(text, reply_markup=reply_markup)


def format_signal_drilldown(db_path: Path, signal_id: str) -> tuple[str, InlineKeyboardMarkup | None]:
    """Fetch immutable signal, evidence, and lifecycle events from SQLite."""
    conn = get_connection(db_path)
    try:
        sig = conn.execute("SELECT * FROM signals WHERE signal_id = ?;", (signal_id,)).fetchone()
        if not sig:
            return f"Signal '{signal_id}' not found.", None
        ev_rows = conn.execute(
            "SELECT metric_name, metric_value FROM signal_evidence WHERE signal_id = ? ORDER BY id ASC;",
            (signal_id,),
        ).fetchall()
        evt_rows = conn.execute(
            "SELECT from_status, to_status, note, created_at_utc FROM signal_events WHERE signal_id = ? ORDER BY id ASC;",
            (signal_id,),
        ).fetchall()
    finally:
        conn.close()

    esc = lambda v: html.escape(str(v), quote=False)
    lines = [
        f"📌 <b>SIGNAL DRILL-DOWN</b> [<code>{esc(sig['signal_id'])}</code>]",
        "━━━━━━━━━━━━━━━━━━━━",
        f"<b>{esc(sig['symbol'])}</b> ({esc(sig['exchange'])}) | <code>{esc(sig['side'])}</code> | <i>{esc(sig['strategy_id'])} v{esc(sig['strategy_version'])}</i>",
        f"• <b>Entry</b>: <code>₹{sig['entry_price']:,.2f}</code>  |  <b>SL</b>: <code>₹{sig['stop_loss']:,.2f}</code>  |  <b>Tgt</b>: <code>₹{sig['target_price']:,.2f}</code> (<code>{sig['risk_reward']:.1f}R</code>)",
        f"• <b>Score</b>: <code>{sig['score']}/100</code>  |  <b>DQ</b>: <code>{sig['data_quality_score']}/100</code>  |  <b>Status</b>: <code>{esc(sig['status'])}</code>",
    ]
    if sig["rejection_reason"]:
        lines.append(f"• <b>Reason</b>: {esc(sig['rejection_reason'])}")
    if ev_rows:
        lines.append("\n<b>Evidence:</b>")
        for r in ev_rows:
            lines.append(f"  • {esc(r['metric_name'])}: <code>{esc(r['metric_value'])}</code>")
    if evt_rows:
        lines.append("\n<b>Lifecycle:</b>")
        for r in evt_rows:
            lines.append(f"  • <code>{esc(r['created_at_utc'][:16])}</code> {esc(r['from_status'])} → <b>{esc(r['to_status'])}</b> ({esc(r['note'])})")

    buttons: list[list[InlineKeyboardButton]] = []
    if str(sig["status"]).upper() in {"GENERATED", "VALIDATED"}:
        buttons.append([
            InlineKeyboardButton("Approve Signal", callback_data=f"sigact:approve:{sig['signal_id']}"),
            InlineKeyboardButton("Reject Signal", callback_data=f"sigact:reject:{sig['signal_id']}"),
        ])
    buttons.append([InlineKeyboardButton(f"Paper Buy {sig['symbol']}", callback_data=f"pbuy:{sig['signal_id']}")])
    buttons.append([InlineKeyboardButton("Back to Swing", callback_data="page:swing:0")])
    markup = InlineKeyboardMarkup(buttons)
    return "\n".join(lines), markup


def format_swing_page(db_path: Path, offset: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT signal_id, symbol, exchange, entry_price, stop_loss, target_price, score, status "
            "FROM signals ORDER BY created_at_utc DESC LIMIT 50;"
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return "No swing signals recorded yet. Run /swing after syncing market data.", build_main_menu()

    total = len(rows)
    page_rows = rows[offset : offset + PAGE_SIZE]
    lines = [
        f"📊 <b>IQTS SWING SIGNALS</b> ({offset + 1}–{offset + len(page_rows)} of {total})",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    item_buttons: list[tuple[str, str]] = []
    for r in page_rows:
        sym_e = html.escape(str(r["symbol"]), quote=False)
        ex_e = html.escape(str(r["exchange"]), quote=False)
        st_e = html.escape(str(r["status"]), quote=False)
        id_e = html.escape(str(r["signal_id"]), quote=False)
        icon = "🟢" if str(r["status"]).upper() in {"VALIDATED", "APPROVED"} else "⚪"
        lines.append(
            f"\n{icon} <b>{sym_e}</b> ({ex_e}) — <code>{r['score']}/100</code> [<code>{st_e}</code>]\n"
            f"   Entry: <code>₹{r['entry_price']:,.2f}</code>  |  SL: <code>₹{r['stop_loss']:,.2f}</code>  |  Tgt: <code>₹{r['target_price']:,.2f}</code>\n"
            f"   ID: <code>{id_e}</code>"
        )
        item_buttons.append((f"Inspect {r['symbol']} ({r['score']})", f"sig:{r['signal_id']}"))
    return "\n".join(lines), build_paginated_keyboard("swing", offset, total, item_buttons)



async def _guard(
    update: Update,
    command: str,
    cfg: IQTSConfig,
    rate_limiter: UserRateLimiter | None = None,
) -> bool:
    user = update.effective_user
    user_id = user.id if user else None
    chat_type = update.effective_chat.type if update.effective_chat else None
    allowed, reason = is_command_allowed(command, user_id, cfg, rate_limiter=rate_limiter, chat_type=chat_type)
    if cfg.db_path.exists():
        await asyncio.to_thread(record_audit_event, cfg.db_path, user_id, command, reason)
    if not allowed:
        if update.effective_message:
            if reason == "UNAUTHORIZED_USER":
                msg = "Access denied: unauthorized Telegram user."
            elif reason == "PRIVATE_CHAT_ONLY":
                msg = "Command blocked: IQTS only responds in private 1-on-1 chats."
            elif reason == "RATE_LIMITED":
                msg = "Please wait a moment before sending another command."
            else:
                msg = "Command blocked: IQTS is currently in read-only mode."
            await update.effective_message.reply_text(msg)
        return False
    return True


def create_application(cfg: IQTSConfig, log_file: Path) -> Application:
    """Construct the python-telegram-bot Application with holiday-aware JobQueue and handlers."""

    async def post_init(application: Application) -> None:
        commands = [
            BotCommand("start", "Open IQTS menu"),
            BotCommand("help", "List all commands"),
            BotCommand("status", "System status summary"),
            BotCommand("health", "Full diagnostics, backups & imports"),
            BotCommand("syncdata", "Sync Yahoo + Google Sheets data"),
            BotCommand("importudiff", "Import NSE CM-UDiFF ZIP"),
            BotCommand("importbse", "Import BSE Bhavcopy CSV/ZIP"),
            BotCommand("regime", "Nifty 50 market regime"),
            BotCommand("swing", "Run Swing Breakout + RS126 scan"),
            BotCommand("backtest", "Run portfolio backtest"),
            BotCommand("walkforward", "Run rolling OOS walk-forward"),
            BotCommand("breadth", "Market breadth & sector rotation"),
            BotCommand("fo", "NSE F&O PCR & Max Pain (research)"),
            BotCommand("watch", "View or add watchlist symbol"),
            BotCommand("alert", "Set price alert"),
            BotCommand("alerts", "List active price alerts"),
            BotCommand("exportcsv", "Export trade journal CSV"),
            BotCommand("momentum", "Top 10 momentum ranking"),
            BotCommand("intraday", "Intraday ORB/VWAP (RESEARCH_ONLY)"),
            BotCommand("fundamentals", "Fundamental score & Lynch class"),
            BotCommand("news", "Fetch Google News RSS sentiment"),
            BotCommand("ranker", "Master multi-factor stock ranker"),
            BotCommand("portfolio", "Paper portfolio & P&L"),
            BotCommand("positions", "Open paper positions"),
            BotCommand("risk", "Portfolio risk & exposure"),
            BotCommand("paperbuy", "Execute paper BUY"),
            BotCommand("papersell", "Execute paper SELL"),
            BotCommand("backup", "Create & verify SQLite backup"),
        ]
        try:
            await application.bot.set_my_commands(commands)
        except Exception:
            logger.debug("Skipping set_my_commands in offline/test environment.")

    app = ApplicationBuilder().token(cfg.telegram_bot_token).post_init(post_init).build()
    limiter = UserRateLimiter(cooldown_seconds=cfg.rate_limit_seconds)

    async def heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
        if cfg.db_path.exists():
            await asyncio.to_thread(record_heartbeat, cfg.db_path, note="JOBQUEUE_OK")

    async def scheduled_market_job(context: ContextTypes.DEFAULT_TYPE) -> None:
        job_name = context.job.name if context.job else "unknown"
        if not cfg.db_path.exists():
            return
        now_ist = datetime.now(IST)
        run_date = now_ist.date().isoformat()
        ok, reason = await asyncio.to_thread(should_run_market_job, job_name, now_ist, cfg.holidays, cfg.db_path)
        if not ok:
            logger.info("Skipping scheduled job %s: %s", job_name, reason)
            return
        locked = await asyncio.to_thread(acquire_job_lock, cfg.db_path, job_name, run_date)
        if not locked:
            return
        try:
            if job_name in {"pre_market_sync", "eod_data_sync"}:
                rep = await asyncio.to_thread(
                    sync_all_market_data, cfg.db_path, cfg.holidays, cfg.google_finance_sheet_csv_url
                )
                triggered = await asyncio.to_thread(evaluate_active_alerts, cfg.db_path, False)
                eod_exits = []
                if job_name == "eod_data_sync":
                    eod_exits = await asyncio.to_thread(evaluate_open_paper_positions_eod, cfg.db_path, cfg.risk_policy, False)
                    await asyncio.to_thread(record_equity_snapshot, cfg.db_path, cfg.risk_policy)
                details = f"yahoo={rep.yahoo_saved}, gf={rep.google_finance_saved}, alerts={len(triggered)}, exits={len(eod_exits)}"
            elif job_name == "intraday_research_check":
                cands = await asyncio.to_thread(
                    run_intraday_scan, cfg.db_path, "5m", cfg.strategies.get("intraday"), False
                )
                details = f"intraday_signals={sum(1 for c in cands if c.status == 'RESEARCH_SIGNAL')}"
            elif job_name == "eod_signal_digest":
                _, scands = await asyncio.to_thread(
                    run_swing_scan, cfg.db_path, cfg.strategies.get("swing"), cfg.holidays, True, False
                )
                details = f"swing_validated={sum(1 for c in scands if c.status == 'VALIDATED')}"
            else:
                details = "weekly_review_ok"
            await asyncio.to_thread(complete_job_run, cfg.db_path, job_name, run_date, "COMPLETED", details)
        except Exception as exc:
            await asyncio.to_thread(complete_job_run, cfg.db_path, job_name, run_date, "FAILED", str(exc)[:200])

    if app.job_queue is not None:
        app.job_queue.run_repeating(
            heartbeat_job,
            interval=max(60, cfg.heartbeat_interval_minutes * 60),
            first=5,
            name="iqts_heartbeat",
        )
        for jname, hh, mm in (
            ("pre_market_sync", 8, 45),
            ("intraday_research_check", 12, 30),
            ("eod_data_sync", 16, 15),
            ("eod_signal_digest", 16, 30),
            ("weekly_review", 18, 0),
        ):
            app.job_queue.run_daily(
                scheduled_market_job,
                time=time(hh, mm, tzinfo=IST),
                name=jname,
            )

    async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/start", cfg, limiter):
            return
        await update.effective_message.reply_text(
            f"Welcome to {cfg.app_name} (v{cfg.version}).\n"
            "Live execution is DISABLED. Immutable SignalContract, Paper Trading & Scanners are active.",
            reply_markup=build_main_menu(),
        )

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/help", cfg, limiter):
            return
        await update.effective_message.reply_text(
            f"IQTS v{cfg.version} Commands:\n"
            "System: /status, /health, /calendar, /universe, /settings, /logs, /backup\n"
            "Data: /syncdata, /importudiff <zip>, /importbse <path>, /importfo <zip>\n"
            "Scanners & Backtest: /regime, /swing, /momentum, /top10, /scan, /breadth, /backtest [DAYS], /walkforward [TR] [TE], /intraday [5m|15m]\n"
            "Research: /fundamentals <SYM>, /news [SYM], /sentiment, /ranker, /fo <SYM>\n"
            "Watchlist & Alerts: /watch [SYM], /unwatch <SYM>, /alert <SYM> <ABOVE|BELOW> <PX>, /alerts, /delalert <ID>\n""Signals & Paper Trading: /approve <ID>, /reject <ID> [REASON], /portfolio, /positions, /pnl, /risk, /journal, /exportcsv, /paperbuy, /papersell"
        )

    async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/status", cfg, limiter):
            return
        txt = await asyncio.to_thread(format_status_dashboard, cfg)
        await update.effective_message.reply_text(txt)

    async def health_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/health", cfg, limiter):
            return
        txt = await asyncio.to_thread(format_health_report, cfg)
        await update.effective_message.reply_text(txt)

    async def importudiff_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/importudiff", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /importudiff /path/to/BhavCopy_NSE_CM_0_0_0_YYYYMMDD_F_0000.csv.zip")
            return
        p = Path(context.args[0]).expanduser()
        try:
            rep = await asyncio.to_thread(import_nse_udiff_zip, cfg.db_path, p, None, cfg.holidays)
            await update.effective_message.reply_text(
                f"NSE UDiFF Import ({rep.status}):\nFile: {rep.source_filename}\n"
                f"Saved: {rep.records_saved} | Rejected: {rep.records_rejected}\nSHA-256: {rep.sha256[:16]}..."
            )
        except Exception as exc:
            await update.effective_message.reply_text(f"UDiFF import failed: {exc}")

    async def importbse_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/importbse", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /importbse /path/to/bse_bhavcopy.csv[.zip]")
            return
        p = Path(context.args[0]).expanduser()
        try:
            rep = await asyncio.to_thread(import_bse_bhavcopy, cfg.db_path, p, cfg.holidays)
            await update.effective_message.reply_text(
                f"BSE Bhavcopy Import ({rep.status}):\nFile: {rep.source_filename}\n"
                f"Saved: {rep.records_saved} | Rejected: {rep.records_rejected}\nSHA-256: {rep.sha256[:16]}..."
            )
        except Exception as exc:
            await update.effective_message.reply_text(f"BSE import failed: {exc}")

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
        reg = await asyncio.to_thread(assess_market_regime, cfg.db_path, allow_demo=False)
        await _reply_html(update.effective_message, format_regime_text(reg))

    async def swing_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/swing", cfg, limiter):
            return
        reg, _ = await asyncio.to_thread(
            run_swing_scan, cfg.db_path, cfg.strategies.get("swing"), cfg.holidays, persist_signals=True, allow_demo=False
        )
        txt, markup = await asyncio.to_thread(format_swing_page, cfg.db_path, 0)
        await _reply_html(update.effective_message, f"<b>Regime</b>: <code>{html.escape(reg.regime)}</code>\n\n{txt}", reply_markup=markup)

    async def momentum_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/momentum", cfg, limiter):
            return
        report = await asyncio.to_thread(run_momentum_ranker, cfg.db_path, "NIFTY50", False)
        await _reply_html(update.effective_message, format_momentum_text(report))

    async def backtest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/backtest", cfg, limiter):
            return
        start_d = None
        if context.args:
            try:
                days = max(30, int(context.args[0]))
                from datetime import timedelta
                start_d = (datetime.now(IST).date() - timedelta(days=days)).isoformat()
            except ValueError:
                pass
        await update.effective_message.reply_text("Running deterministic portfolio backtest...")
        res = await asyncio.to_thread(
            run_portfolio_backtest,
            cfg.db_path,
            cfg.strategies.get("swing"),
            cfg.risk_policy,
            start_d,
            None,
            False,
        )
        await _reply_html(update.effective_message, format_backtest_text(res.metrics))

    async def scan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/scan", cfg, limiter):
            return
        reg, cands = await asyncio.to_thread(
            run_swing_scan, cfg.db_path, cfg.strategies.get("swing"), cfg.holidays, persist_signals=True, allow_demo=False
        )
        report = await asyncio.to_thread(run_momentum_ranker, cfg.db_path, "NIFTY50", False)
        await _reply_html(update.effective_message, format_scan_text(reg, cands, report))

    async def portfolio_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/portfolio", cfg, limiter):
            return
        p = await asyncio.to_thread(get_portfolio_summary, cfg.db_path, cfg.risk_policy)
        await _reply_html(update.effective_message, format_portfolio_text(p))

    async def positions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/positions", cfg, limiter):
            return
        p = await asyncio.to_thread(get_portfolio_summary, cfg.db_path, cfg.risk_policy)
        await _reply_html(update.effective_message, format_positions_text(p))

    async def risk_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/risk", cfg, limiter):
            return
        p = await asyncio.to_thread(get_portfolio_summary, cfg.db_path, cfg.risk_policy)
        await _reply_html(update.effective_message, format_risk_text(p, cfg.risk_policy))

    async def journal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/journal", cfg, limiter):
            return
        trades = await asyncio.to_thread(get_recent_journal, cfg.db_path, limit=10)
        await _reply_html(update.effective_message, format_journal_text(trades))

    async def paperbuy_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/paperbuy", cfg, limiter):
            return
        args = context.args
        if not args:
            await update.effective_message.reply_text("Usage: /paperbuy SYMBOL [ENTRY SL TARGET]")
            return
        sym = args[0].upper()
        if len(args) >= 4:
            entry, sl, tgt = float(args[1]), float(args[2]), float(args[3])
        else:
            _, cands = await asyncio.to_thread(
                run_swing_scan, cfg.db_path, cfg.strategies.get("swing"), cfg.holidays, False, False
            )
            match = next((c for c in cands if c.symbol == sym and c.status == "VALIDATED"), None)
            if not match:
                await update.effective_message.reply_text(
                    f"No validated swing signal for {sym}. Pass explicit prices: /paperbuy {sym} ENTRY SL TARGET"
                )
                return
            entry, sl, tgt = match.entry, match.stop_loss, match.target
        res = await asyncio.to_thread(execute_paper_buy, cfg.db_path, cfg.risk_policy, sym, entry, sl, tgt)
        await update.effective_message.reply_text(res.message)

    async def papersell_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/papersell", cfg, limiter):
            return
        args = context.args
        if not args:
            await update.effective_message.reply_text("Usage: /papersell SYMBOL [QTY]")
            return
        sym = args[0].upper()
        qty = int(args[1]) if len(args) >= 2 else None
        inst, target_exch = await asyncio.to_thread(resolve_symbol_with_exchange, cfg.db_path, sym)
        s = await asyncio.to_thread(load_daily_series, cfg.db_path, inst.instrument_id, allow_demo=False, exchange=target_exch) if inst else None
        if not s:
            await update.effective_message.reply_text(f"No latest market price found for {sym}.")
            return
        res = await asyncio.to_thread(execute_paper_sell, cfg.db_path, cfg.risk_policy, sym, float(s.closes[-1]), quantity=qty)
        await update.effective_message.reply_text(res.message)

    async def intraday_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/intraday", cfg, limiter):
            return
        tf = context.args[0] if context.args and context.args[0] in {"5m", "15m"} else "5m"
        cands = await asyncio.to_thread(
            run_intraday_scan, cfg.db_path, timeframe=tf, strategy_cfg=cfg.strategies.get("intraday"), allow_demo=False
        )
        sigs = [c for c in cands if c.status == "RESEARCH_SIGNAL"]
        await _reply_html(update.effective_message, format_intraday_text(sigs, len(cands), tf))

    async def fundamentals_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/fundamentals", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /fundamentals SYMBOL")
            return
        ev = await asyncio.to_thread(evaluate_fundamentals, cfg.db_path, context.args[0])
        if not ev:
            await update.effective_message.reply_text(f"Unknown symbol '{context.args[0]}'.")
            return
        await _reply_html(update.effective_message, format_fundamentals_text(ev))

    async def news_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/news", cfg, limiter):
            return
        sym = context.args[0].upper() if context.args else None
        items = await asyncio.to_thread(fetch_google_news_rss, cfg.db_path, sym)
        await _reply_html(update.effective_message, format_news_text(items))

    async def sentiment_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/sentiment", cfg, limiter):
            return
        summ = await asyncio.to_thread(get_sentiment_summary, cfg.db_path)
        await update.effective_message.reply_text(
            f"NEWS SENTIMENT SUMMARY: POSITIVE={summ['POSITIVE']} | NEGATIVE={summ['NEGATIVE']} | NEUTRAL={summ['NEUTRAL']}"
        )

    async def ranker_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/ranker", cfg, limiter):
            return
        rows = await asyncio.to_thread(run_master_ranker, cfg.db_path, allow_demo=False)
        await _reply_html(update.effective_message, format_ranker_text(rows))

    async def calendar_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/calendar", cfg, limiter):
            return
        now_ist = datetime.now(IST)
        await update.effective_message.reply_text(
            f"NSE/BSE Session: {'OPEN' if is_market_open(now_ist, cfg.holidays) else 'CLOSED'}\n"
            f"Latest Expected Trading Date: {latest_expected_trading_date(now_ist, cfg.holidays)}\n"
            f"Next Trading Date: {next_trading_date(now_ist.date(), cfg.holidays)}"
        )

    async def universe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/universe", cfg, limiter):
            return
        items = await asyncio.to_thread(list_instruments, cfg.db_path, liquid_only=True)
        syms = ", ".join((i.nse_symbol or i.instrument_id) for i in items)
        await update.effective_message.reply_text(f"Liquid Universe ({len(items)}):\n{syms}")

    async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/settings", cfg, limiter):
            return
        await update.effective_message.reply_text(
            f"Version: {cfg.version}\nTimezone: {cfg.timezone}\n"
            f"Live Execution: DISABLED\nRead-Only Mode: {'ON' if cfg.read_only_mode else 'OFF'}"
        )

    async def logs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/logs", cfg, limiter):
            return
        errors = await asyncio.to_thread(read_recent_errors, log_file, max_lines=10)
        await update.effective_message.reply_text("Recent Errors:\n" + "\n".join(errors) if errors else "No recent errors in log.")

    async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/backup", cfg, limiter):
            return
        res = await asyncio.to_thread(
            create_backup,
            cfg.db_path,
            cfg.backup_dir,
            android_backup_dir=cfg.android_backup_dir,
            max_local_backups=cfg.max_local_backups,
            max_android_backups=cfg.max_android_backups,
        )
        await update.effective_message.reply_text(
            f"Backup created: {res.backup_path.name} ({res.size_bytes} bytes)\nSHA-256: {res.sha256[:16]}..."
        )

    async def walkforward_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/walkforward", cfg, limiter):
            return
        train_b = int(context.args[0]) if context.args and context.args[0].isdigit() else 252
        test_b = int(context.args[1]) if len(context.args) >= 2 and context.args[1].isdigit() else 63
        await update.effective_message.reply_text(f"Running walk-forward validation (train={train_b}, test={test_b})...")
        wins = await asyncio.to_thread(
            run_walk_forward,
            cfg.db_path,
            cfg.strategies.get("swing"),
            cfg.risk_policy,
            train_b,
            test_b,
            False,
        )
        await _reply_html(update.effective_message, format_walkforward_text(wins))

    async def breadth_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/breadth", cfg, limiter):
            return
        rep = await asyncio.to_thread(compute_market_breadth, cfg.db_path, False)
        await _reply_html(update.effective_message, format_breadth_text(rep))

    async def importfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/importfo", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /importfo /path/to/BhavCopy_NSE_FO_...csv.zip")
            return
        fp = Path(context.args[0]).expanduser()
        try:
            rep = await asyncio.to_thread(import_nse_fo_udiff_zip, cfg.db_path, fp, None)
            await update.effective_message.reply_text(
                f"NSE F&O Import ({rep.status}):\nFile: {rep.source_filename}\n"
                f"Saved: {rep.records_saved} | Rejected: {rep.records_rejected}\nSHA-256: {rep.sha256[:16]}..."
            )
        except Exception as exc:
            await update.effective_message.reply_text(f"F&O import failed: {exc}")

    async def fo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/fo", cfg, limiter):
            return
        sym = context.args[0].upper() if context.args else "NIFTY"
        rep = await asyncio.to_thread(analyze_fo_symbol, cfg.db_path, sym)
        await _reply_html(update.effective_message, format_fo_text(rep, sym))

    async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/approve", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /approve SIGNAL_ID")
            return
        _, msg = await asyncio.to_thread(transition_signal_status, cfg.db_path, context.args[0], "APPROVED", "Approved via Telegram")
        await update.effective_message.reply_text(msg)

    async def reject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/reject", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /reject SIGNAL_ID [REASON]")
            return
        reason = " ".join(context.args[1:]).strip() or "Rejected via Telegram"
        _, msg = await asyncio.to_thread(transition_signal_status, cfg.db_path, context.args[0], "REJECTED", reason)
        await update.effective_message.reply_text(msg)

    async def watch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/watch", cfg, limiter):
            return
        if not context.args:
            entries = await asyncio.to_thread(list_watchlist, cfg.db_path, False)
            await _reply_html(update.effective_message, format_watchlist_text(entries))
            return
        sym = context.args[0].upper()
        note = " ".join(context.args[1:]).strip()
        _, msg = await asyncio.to_thread(add_watch, cfg.db_path, sym, note)
        await update.effective_message.reply_text(msg)

    async def unwatch_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/unwatch", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /unwatch SYMBOL")
            return
        _, msg = await asyncio.to_thread(remove_watch, cfg.db_path, context.args[0])
        await update.effective_message.reply_text(msg)

    async def alert_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/alert", cfg, limiter):
            return
        if len(context.args) < 3:
            await update.effective_message.reply_text("Usage: /alert SYMBOL ABOVE|BELOW PRICE")
            return
        try:
            px = float(context.args[2])
        except ValueError:
            await update.effective_message.reply_text("Price must be a valid number.")
            return
        _, msg = await asyncio.to_thread(create_price_alert, cfg.db_path, context.args[0], context.args[1], px)
        await update.effective_message.reply_text(msg)

    async def alerts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/alerts", cfg, limiter):
            return
        items = await asyncio.to_thread(list_price_alerts, cfg.db_path, True)
        await _reply_html(update.effective_message, format_alerts_text(items))

    async def delalert_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/delalert", cfg, limiter):
            return
        if not context.args:
            await update.effective_message.reply_text("Usage: /delalert ALERT_ID")
            return
        _, msg = await asyncio.to_thread(cancel_price_alert, cfg.db_path, context.args[0])
        await update.effective_message.reply_text(msg)

    async def exportcsv_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/exportcsv", cfg, limiter):
            return
        csv_bytes = await asyncio.to_thread(export_journal_csv_bytes, cfg.db_path)
        bio = io.BytesIO(csv_bytes)
        bio.name = "iqts_trade_journal.csv"
        await update.effective_message.reply_document(document=bio, caption="IQTS Closed Paper Trade Journal (CSV)")

    async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if not q:
            return
        data = q.data or ""
        if data.startswith("page:"):
            _, view, off_str = data.split(":", 2)
            cmd = f"/{view}"
            if not await _guard(update, cmd, cfg, limiter):
                await q.answer()
                return
            await q.answer()
            if view == "swing":
                txt, markup = await asyncio.to_thread(format_swing_page, cfg.db_path, int(off_str))
                await _edit_html(q, txt, reply_markup=markup)
            return

        if data.startswith("sig:"):
            if not await _guard(update, "/swing", cfg, limiter):
                await q.answer()
                return
            await q.answer()
            sig_id = data.split(":", 1)[1]
            txt, markup = await asyncio.to_thread(format_signal_drilldown, cfg.db_path, sig_id)
            await _edit_html(q, txt, reply_markup=markup)
            return

        if data.startswith("sigact:"):
            _, act, sig_id = data.split(":", 2)
            cmd_name = "/approve" if act == "approve" else "/reject"
            if not await _guard(update, cmd_name, cfg, limiter):
                await q.answer()
                return
            await q.answer()
            target_st = "APPROVED" if act == "approve" else "REJECTED"
            _, msg = await asyncio.to_thread(
                transition_signal_status, cfg.db_path, sig_id, target_st, f"{target_st} via inline button"
            )
            txt, markup = await asyncio.to_thread(format_signal_drilldown, cfg.db_path, sig_id)
            await _edit_html(q, f"<b>{html.escape(msg)}</b>\n\n{txt}", reply_markup=markup)
            return

        if data.startswith("pbuy:"):
            if not await _guard(update, "/paperbuy", cfg, limiter):
                await q.answer()
                return
            await q.answer()
            sig_id = data.split(":", 1)[1]
            conn = get_connection(cfg.db_path)
            sig = conn.execute("SELECT * FROM signals WHERE signal_id = ?;", (sig_id,)).fetchone()
            conn.close()
            if not sig:
                await q.message.reply_text(f"Signal {sig_id} not found.")
                return
            res = await asyncio.to_thread(
                execute_paper_buy,
                cfg.db_path,
                cfg.risk_policy,
                str(sig["symbol"]),
                float(sig["entry_price"]),
                float(sig["stop_loss"]),
                float(sig["target_price"]),
                str(sig["strategy_id"]),
                sig_id,
            )
            await q.message.reply_text(res.message)
            return

        action = data.split(":", 1)[-1]
        cmd_map = {
            "status": ("/status", status_cmd),
            "health": ("/health", health_cmd),
            "portfolio": ("/portfolio", portfolio_cmd),
            "swing": ("/swing", swing_cmd),
            "top10": ("/momentum", momentum_cmd),
            "ranker": ("/ranker", ranker_cmd),
            "positions": ("/positions", positions_cmd),
            "risk": ("/risk", risk_cmd),
            "regime": ("/regime", regime_cmd),
            "syncdata": ("/syncdata", syncdata_cmd),
        }
        entry = cmd_map.get(action)
        if not entry:
            await q.answer()
            return
        cmd_name, handler = entry
        if not await _guard(update, cmd_name, cfg, limiter):
            await q.answer()
            return
        await q.answer()
        await handler(update, context)

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("health", health_cmd))
    app.add_handler(CommandHandler("importudiff", importudiff_cmd))
    app.add_handler(CommandHandler("importbse", importbse_cmd))
    app.add_handler(CommandHandler("syncdata", syncdata_cmd))
    app.add_handler(CommandHandler("regime", regime_cmd))
    app.add_handler(CommandHandler("swing", swing_cmd))
    app.add_handler(CommandHandler("momentum", momentum_cmd))
    app.add_handler(CommandHandler("top10", momentum_cmd))
    app.add_handler(CommandHandler("scan", scan_cmd))
    app.add_handler(CommandHandler("backtest", backtest_cmd))
    app.add_handler(CommandHandler("walkforward", walkforward_cmd))
    app.add_handler(CommandHandler("breadth", breadth_cmd))
    app.add_handler(CommandHandler("importfo", importfo_cmd))
    app.add_handler(CommandHandler("fo", fo_cmd))
    app.add_handler(CommandHandler("approve", approve_cmd))
    app.add_handler(CommandHandler("reject", reject_cmd))
    app.add_handler(CommandHandler("watch", watch_cmd))
    app.add_handler(CommandHandler("unwatch", unwatch_cmd))
    app.add_handler(CommandHandler("alert", alert_cmd))
    app.add_handler(CommandHandler("alerts", alerts_cmd))
    app.add_handler(CommandHandler("delalert", delalert_cmd))
    app.add_handler(CommandHandler("exportcsv", exportcsv_cmd))
    app.add_handler(CommandHandler("portfolio", portfolio_cmd))
    app.add_handler(CommandHandler("positions", positions_cmd))
    app.add_handler(CommandHandler("pnl", portfolio_cmd))
    app.add_handler(CommandHandler("risk", risk_cmd))
    app.add_handler(CommandHandler("journal", journal_cmd))
    app.add_handler(CommandHandler("paperbuy", paperbuy_cmd))
    app.add_handler(CommandHandler("papersell", papersell_cmd))
    app.add_handler(CommandHandler("intraday", intraday_cmd))
    app.add_handler(CommandHandler("fundamentals", fundamentals_cmd))
    app.add_handler(CommandHandler("news", news_cmd))
    app.add_handler(CommandHandler("sentiment", sentiment_cmd))
    app.add_handler(CommandHandler("ranker", ranker_cmd))
    app.add_handler(CommandHandler("calendar", calendar_cmd))
    app.add_handler(CommandHandler("universe", universe_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    app.add_handler(CommandHandler("backup", backup_cmd))
    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.exception("Unhandled Telegram update error", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "An internal error occurred while running that command. Check /logs for details."
                )
            except Exception:
                pass

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_error_handler(error_handler)
    return app
