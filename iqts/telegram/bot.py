"""Private Telegram bot interface for IQTS v0.2."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from iqts.data.calendar import IST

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
from iqts.data.calendar import is_market_open, latest_expected_trading_date, next_trading_date
from iqts.database.backup import create_backup
from iqts.database.connection import get_connection
from iqts.security.auth import UserRateLimiter, is_command_allowed, record_audit_event
from iqts.universe.security_master import list_instruments

logger = logging.getLogger("iqts.telegram")


def build_main_menu() -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton("System Health", callback_data="menu:status"),
            InlineKeyboardButton("Market Calendar", callback_data="menu:calendar"),
        ],
        [
            InlineKeyboardButton("Universe Master", callback_data="menu:universe"),
            InlineKeyboardButton("Backup DB", callback_data="menu:backup"),
        ],
        [
            InlineKeyboardButton("Swing Scanner (v0.3)", callback_data="planned:swing"),
            InlineKeyboardButton("Portfolio (v0.4)", callback_data="planned:portfolio"),
        ],
        [
            InlineKeyboardButton("Recent Logs", callback_data="menu:logs"),
            InlineKeyboardButton("Settings", callback_data="menu:settings"),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def format_status_dashboard(cfg: IQTSConfig) -> str:
    """Build the Section 13.4 operational health dashboard with live v0.2 data stats."""
    db_status = "HEALTHY" if cfg.db_path.exists() else "NOT_INITIALIZED"
    symbol_count = 0
    bar_count = 0
    latest_bar = "None"
    hb_status, _ = get_heartbeat_status(cfg.db_path)

    if db_status == "HEALTHY":
        try:
            conn = get_connection(cfg.db_path)
            symbol_count = int(conn.execute("SELECT COUNT(*) FROM symbols;").fetchone()[0])
            bar_count = int(conn.execute("SELECT COUNT(*) FROM market_bars;").fetchone()[0])
            row = conn.execute(
                "SELECT MAX(market_timestamp_utc) AS mx FROM market_bars;"
            ).fetchone()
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

    return (
        f"IQTS SYSTEM HEALTH (v{cfg.version})\n"
        f"Time: {now_ist}\n"
        f"Application: ONLINE (Heartbeat: {hb_status})\n"
        f"Telegram: CONNECTED\n"
        f"Database: {db_status}\n"
        f"Security Master: {symbol_count} symbols\n"
        f"Market Data: {data_status} ({bar_count} bars, latest: {latest_bar})\n"
        f"Swing Engine: PLANNED (v0.3)\n"
        f"Paper Broker: PLANNED (v0.4)\n"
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
            "Live execution is DISABLED. Market data & foundation modules are active.",
            reply_markup=build_main_menu(),
        )

    async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/help", cfg, limiter):
            return
        await update.effective_message.reply_text(
            "Available v0.2 Commands:\n"
            "/start - Main menu\n"
            "/status - System health & data freshness\n"
            "/calendar - NSE/BSE session & next trading day\n"
            "/universe - Security Master summary\n"
            "/settings - Active capital & safety configuration\n"
            "/logs - Recent warnings and errors\n"
            "/backup - Create SQLite backup with SHA-256\n"
            "/help - Show this help"
        )

    async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await _guard(update, "/status", cfg, limiter):
            return
        await update.effective_message.reply_text(format_status_dashboard(cfg))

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
        if data == "menu:status":
            if await _guard(update, "/status", cfg, limiter):
                await query.message.reply_text(format_status_dashboard(cfg))
        elif data == "menu:calendar":
            await calendar_cmd(update, context)
        elif data == "menu:universe":
            await universe_cmd(update, context)
        elif data == "menu:backup":
            await backup_cmd(update, context)
        elif data == "menu:logs":
            await logs_cmd(update, context)
        elif data == "menu:settings":
            await settings_cmd(update, context)
        elif data.startswith("planned:"):
            await query.message.reply_text("This module is scheduled for a future milestone.")

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("health", status_cmd))
    app.add_handler(CommandHandler("calendar", calendar_cmd))
    app.add_handler(CommandHandler("universe", universe_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CommandHandler("logs", logs_cmd))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(CallbackQueryHandler(menu_callback))

    return app
