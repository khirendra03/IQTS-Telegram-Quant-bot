"""Versioned SQLite schema migrations for IQTS."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from iqts.database.connection import get_connection


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="001_initial_foundation_schema",
        sql="""
        CREATE TABLE IF NOT EXISTS system_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'INFO',
            message TEXT NOT NULL,
            metadata_json TEXT,
            created_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_user_id INTEGER,
            action TEXT NOT NULL,
            status TEXT NOT NULL,
            details TEXT,
            created_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS notification_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            delivery_status TEXT NOT NULL,
            error_message TEXT,
            created_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS data_quality_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            symbol TEXT,
            issue_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            details TEXT,
            resolved INTEGER NOT NULL DEFAULT 0,
            created_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS strategies (
            strategy_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            version TEXT NOT NULL,
            engine_type TEXT NOT NULL,
            eligibility TEXT NOT NULL,
            config_json TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS signals (
            signal_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            side TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            entry_price REAL NOT NULL,
            stop_loss REAL NOT NULL,
            target_price REAL NOT NULL,
            risk_reward REAL NOT NULL,
            score INTEGER NOT NULL,
            data_quality_score INTEGER NOT NULL,
            status TEXT NOT NULL,
            rejection_reason TEXT,
            data_timestamp_utc TEXT NOT NULL,
            strategy_version TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            FOREIGN KEY (strategy_id) REFERENCES strategies(strategy_id)
        );

        CREATE TABLE IF NOT EXISTS signal_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id TEXT NOT NULL,
            from_status TEXT,
            to_status TEXT NOT NULL,
            note TEXT,
            created_at_utc TEXT NOT NULL,
            FOREIGN KEY (signal_id) REFERENCES signals(signal_id)
        );

        CREATE TABLE IF NOT EXISTS paper_orders (
            order_id TEXT PRIMARY KEY,
            signal_id TEXT,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            side TEXT NOT NULL,
            order_type TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            limit_price REAL,
            status TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            FOREIGN KEY (signal_id) REFERENCES signals(signal_id)
        );

        CREATE TABLE IF NOT EXISTS positions (
            position_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            avg_entry_price REAL NOT NULL,
            stop_loss REAL NOT NULL,
            target_price REAL NOT NULL,
            status TEXT NOT NULL,
            opened_at_utc TEXT NOT NULL,
            closed_at_utc TEXT,
            FOREIGN KEY (strategy_id) REFERENCES strategies(strategy_id)
        );

        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cash_balance_inr REAL NOT NULL,
            deployed_capital_inr REAL NOT NULL,
            reserved_capital_inr REAL NOT NULL,
            unrealized_pnl_inr REAL NOT NULL,
            realized_pnl_inr REAL NOT NULL,
            total_equity_inr REAL NOT NULL,
            snapshot_at_utc TEXT NOT NULL
        );
        """,
    ),
    Migration(
        version=2,
        name="002_market_data_and_security_master",
        sql="""
        CREATE TABLE IF NOT EXISTS symbols (
            instrument_id TEXT PRIMARY KEY,
            isin TEXT UNIQUE,
            company_name TEXT NOT NULL,
            nse_symbol TEXT,
            bse_code TEXT,
            exchange_primary TEXT NOT NULL DEFAULT 'NSE',
            segment TEXT NOT NULL DEFAULT 'CM',
            instrument_type TEXT NOT NULL DEFAULT 'EQ',
            sector TEXT,
            lot_size INTEGER NOT NULL DEFAULT 1,
            is_liquid_universe INTEGER NOT NULL DEFAULT 0,
            trading_status TEXT NOT NULL DEFAULT 'ACTIVE',
            updated_at_utc TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_symbols_nse ON symbols(nse_symbol);
        CREATE INDEX IF NOT EXISTS idx_symbols_bse ON symbols(bse_code);

        CREATE TABLE IF NOT EXISTS market_bars (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id TEXT NOT NULL,
            exchange TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            market_timestamp_utc TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'INR',
            adjustment_status TEXT NOT NULL,
            provider TEXT NOT NULL,
            data_quality_status TEXT NOT NULL,
            data_quality_score INTEGER NOT NULL,
            source_reference TEXT,
            retrieved_at_utc TEXT NOT NULL,
            UNIQUE(instrument_id, timeframe, market_timestamp_utc, adjustment_status),
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        CREATE INDEX IF NOT EXISTS idx_bars_lookup
            ON market_bars(instrument_id, timeframe, market_timestamp_utc);

        CREATE TABLE IF NOT EXISTS market_quotes (
            instrument_id TEXT NOT NULL,
            exchange TEXT NOT NULL,
            last_price REAL NOT NULL,
            volume REAL,
            market_timestamp_utc TEXT NOT NULL,
            provider TEXT NOT NULL,
            data_quality_status TEXT NOT NULL,
            retrieved_at_utc TEXT NOT NULL,
            PRIMARY KEY (instrument_id, provider),
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        CREATE TABLE IF NOT EXISTS corporate_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id TEXT NOT NULL,
            action_type TEXT NOT NULL,
            ex_date TEXT NOT NULL,
            ratio_or_amount REAL NOT NULL,
            source_reference TEXT,
            created_at_utc TEXT NOT NULL,
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        CREATE TABLE IF NOT EXISTS exchange_holidays (
            exchange TEXT NOT NULL,
            holiday_date TEXT NOT NULL,
            description TEXT NOT NULL,
            PRIMARY KEY (exchange, holiday_date)
        );
        """,
    ),
    Migration(
        version=3,
        name="003_paper_trading_and_risk",
        sql="""
        CREATE TABLE IF NOT EXISTS paper_account (
            account_id TEXT PRIMARY KEY,
            starting_capital_paise INTEGER NOT NULL,
            cash_balance_paise INTEGER NOT NULL,
            reserved_capital_paise INTEGER NOT NULL,
            realized_pnl_paise INTEGER NOT NULL DEFAULT 0,
            total_charges_paise INTEGER NOT NULL DEFAULT 0,
            updated_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS paper_fills (
            fill_id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            side TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            fill_price_paise INTEGER NOT NULL,
            gross_value_paise INTEGER NOT NULL,
            charges_paise INTEGER NOT NULL,
            charges_breakdown_json TEXT NOT NULL,
            filled_at_utc TEXT NOT NULL,
            FOREIGN KEY (order_id) REFERENCES paper_orders(order_id)
        );

        CREATE TABLE IF NOT EXISTS trade_history (
            trade_id TEXT PRIMARY KEY,
            position_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            exchange TEXT NOT NULL,
            strategy_id TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            entry_price_paise INTEGER NOT NULL,
            exit_price_paise INTEGER NOT NULL,
            gross_pnl_paise INTEGER NOT NULL,
            charges_paise INTEGER NOT NULL,
            net_pnl_paise INTEGER NOT NULL,
            r_multiple REAL NOT NULL,
            exit_reason TEXT NOT NULL,
            opened_at_utc TEXT NOT NULL,
            closed_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS risk_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            total_equity_paise INTEGER NOT NULL,
            deployed_capital_paise INTEGER NOT NULL,
            open_stop_risk_paise INTEGER NOT NULL,
            risk_pct REAL NOT NULL,
            open_positions_count INTEGER NOT NULL,
            sector_exposure_json TEXT NOT NULL,
            snapshot_at_utc TEXT NOT NULL
        );
        """,
    ),
    Migration(
        version=4,
        name="004_fundamentals_and_news",
        sql="""
        CREATE TABLE IF NOT EXISTS fundamentals (
            instrument_id TEXT NOT NULL,
            as_of_date TEXT NOT NULL,
            revenue_cagr_pct REAL,
            eps_cagr_pct REAL,
            roe_pct REAL,
            roce_pct REAL,
            operating_margin_pct REAL,
            debt_to_equity REAL,
            interest_coverage REAL,
            ocf_inr REAL,
            fcf_inr REAL,
            pe_ratio REAL,
            pb_ratio REAL,
            ev_ebitda REAL,
            earnings_consistency_years INTEGER,
            dividend_yield_pct REAL,
            provider TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            PRIMARY KEY (instrument_id, as_of_date),
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        CREATE TABLE IF NOT EXISTS news_items (
            news_id TEXT PRIMARY KEY,
            instrument_id TEXT,
            symbol TEXT,
            headline TEXT NOT NULL,
            source TEXT NOT NULL,
            published_at_utc TEXT NOT NULL,
            category TEXT NOT NULL,
            sentiment TEXT NOT NULL,
            confidence REAL NOT NULL,
            source_url TEXT,
            created_at_utc TEXT NOT NULL
        );
        """,
    ),
    Migration(
        version=5,
        name="005_v061_hardening",
        sql="""
        ALTER TABLE positions ADD COLUMN entry_charges_paise INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE positions ADD COLUMN remaining_entry_charges_paise INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE trade_history ADD COLUMN entry_charges_paise INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE trade_history ADD COLUMN exit_charges_paise INTEGER NOT NULL DEFAULT 0;

        CREATE TABLE IF NOT EXISTS market_bars_v061 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id TEXT NOT NULL,
            exchange TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            market_timestamp_utc TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'INR',
            adjustment_status TEXT NOT NULL,
            provider TEXT NOT NULL,
            data_quality_status TEXT NOT NULL,
            data_quality_score INTEGER NOT NULL,
            source_reference TEXT,
            retrieved_at_utc TEXT NOT NULL,
            UNIQUE(instrument_id, exchange, timeframe, market_timestamp_utc, adjustment_status),
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        INSERT OR IGNORE INTO market_bars_v061 (
            id, instrument_id, exchange, timeframe, market_timestamp_utc,
            open, high, low, close, volume, currency, adjustment_status,
            provider, data_quality_status, data_quality_score, source_reference, retrieved_at_utc
        )
        SELECT
            id, instrument_id, exchange, timeframe, market_timestamp_utc,
            open, high, low, close, volume, currency, adjustment_status,
            provider, data_quality_status, data_quality_score, source_reference, retrieved_at_utc
        FROM market_bars;

        DROP TABLE market_bars;
        ALTER TABLE market_bars_v061 RENAME TO market_bars;

        CREATE INDEX IF NOT EXISTS idx_bars_lookup
            ON market_bars(instrument_id, exchange, timeframe, market_timestamp_utc);
        """,
    ),
    Migration(
        version=6,
        name="006_v070_foundation",
        sql="""
        ALTER TABLE signals ADD COLUMN instrument_id TEXT;
        ALTER TABLE signals ADD COLUMN configuration_hash TEXT;
        ALTER TABLE signals ADD COLUMN source_hash TEXT;

        CREATE TABLE IF NOT EXISTS strategy_versions (
            strategy_id TEXT NOT NULL,
            version TEXT NOT NULL,
            config_hash TEXT NOT NULL,
            config_json TEXT NOT NULL,
            eligibility TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            PRIMARY KEY (strategy_id, version)
        );

        CREATE TABLE IF NOT EXISTS risk_decisions (
            decision_id TEXT PRIMARY KEY,
            signal_id TEXT NOT NULL,
            approved INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            planned_value_paise INTEGER NOT NULL,
            planned_risk_paise INTEGER NOT NULL,
            correlation_status TEXT NOT NULL,
            max_correlation REAL,
            rejection_reasons_json TEXT NOT NULL,
            decided_at_utc TEXT NOT NULL,
            FOREIGN KEY (signal_id) REFERENCES signals(signal_id)
        );

        CREATE TABLE IF NOT EXISTS signal_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_id TEXT NOT NULL,
            metric_name TEXT NOT NULL,
            metric_value TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            FOREIGN KEY (signal_id) REFERENCES signals(signal_id)
        );

        CREATE TABLE IF NOT EXISTS data_imports (
            import_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            exchange TEXT NOT NULL,
            source_filename TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            records_total INTEGER NOT NULL,
            records_saved INTEGER NOT NULL,
            records_rejected INTEGER NOT NULL,
            status TEXT NOT NULL,
            imported_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS job_runs (
            job_name TEXT NOT NULL,
            run_date_ist TEXT NOT NULL,
            status TEXT NOT NULL,
            details TEXT,
            started_at_utc TEXT NOT NULL,
            finished_at_utc TEXT,
            PRIMARY KEY (job_name, run_date_ist)
        );
        """,
    ),
    Migration(
        version=7,
        name="007_fo_bhavcopy_research",
        sql="""
        CREATE TABLE IF NOT EXISTS fo_bhavcopy (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            instrument_type TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            strike_price REAL NOT NULL DEFAULT 0.0,
            option_type TEXT NOT NULL DEFAULT 'XX',
            close_price REAL NOT NULL,
            open_interest INTEGER NOT NULL DEFAULT 0,
            change_in_oi INTEGER NOT NULL DEFAULT 0,
            contracts_traded INTEGER NOT NULL DEFAULT 0,
            provider TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            UNIQUE(trade_date, symbol, instrument_type, expiry_date, strike_price, option_type)
        );

        CREATE INDEX IF NOT EXISTS idx_fo_lookup
            ON fo_bhavcopy(symbol, trade_date, expiry_date);
        """,
    ),
    Migration(
        version=8,
        name="008_watchlist_and_alerts",
        sql="""
        CREATE TABLE IF NOT EXISTS watchlist (
            symbol TEXT PRIMARY KEY,
            note TEXT,
            added_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS price_alerts (
            alert_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            condition TEXT NOT NULL,
            target_price REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            created_at_utc TEXT NOT NULL,
            triggered_at_utc TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_alerts_active
            ON price_alerts(status, symbol);
        """,
    ),
    Migration(
        version=9,
        name="009_v110_pit_universe_and_news_raw",
        sql="""
        ALTER TABLE news_items ADD COLUMN published_at_raw TEXT;

        CREATE TABLE IF NOT EXISTS universe_membership (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            universe_name TEXT NOT NULL,
            instrument_id TEXT NOT NULL,
            effective_from TEXT NOT NULL,
            effective_to TEXT,
            source_reference TEXT,
            created_at_utc TEXT NOT NULL,
            UNIQUE(universe_name, instrument_id, effective_from),
            FOREIGN KEY (instrument_id) REFERENCES symbols(instrument_id)
        );

        CREATE INDEX IF NOT EXISTS idx_universe_membership_lookup
            ON universe_membership(universe_name, effective_from, effective_to);
        """,
    ),
)


def _split_sql_statements(sql: str) -> list[str]:
    """Split SQL script into individual complete statements without implicit commits."""
    stmts: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        candidate = "\n".join(buf)
        if sqlite3.complete_statement(candidate):
            cleaned = candidate.strip()
            if cleaned:
                stmts.append(cleaned)
            buf = []
    leftover = "\n".join(buf).strip()
    if leftover:
        stmts.append(leftover)
    return stmts


def run_migrations(db_path: Path) -> list[str]:
    """Apply all pending SQLite migrations atomically in order."""
    conn: sqlite3.Connection = get_connection(db_path)
    applied_now: list[str] = []
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at_utc TEXT NOT NULL
            );
            """
        )
        rows = conn.execute("SELECT version FROM schema_migrations;").fetchall()
        applied_versions = {int(r["version"]) for r in rows}

        for mig in MIGRATIONS:
            if mig.version in applied_versions:
                continue
            conn.execute("BEGIN IMMEDIATE;")
            try:
                for stmt in _split_sql_statements(mig.sql):
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at_utc) VALUES (?, ?, ?);",
                    (mig.version, mig.name, datetime.now(timezone.utc).isoformat()),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            applied_now.append(mig.name)
    finally:
        conn.close()
    return applied_now
