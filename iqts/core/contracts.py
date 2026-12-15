"""Immutable SignalContract, Strategy Registry, and Signal Lifecycle Persistence (v0.7.0)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from iqts.database.connection import transaction


class SignalSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class DataQuality(str, Enum):
    VALID = "VALID"
    SUSPECT = "SUSPECT"
    INCOMPLETE = "INCOMPLETE"
    REJECTED = "REJECTED"


class ExecutionMode(str, Enum):
    RESEARCH = "RESEARCH"
    PAPER = "PAPER"
    DISABLED = "DISABLED"


def compute_config_hash(config_dict: dict[str, Any]) -> str:
    """Return deterministic SHA-256 hex digest of a strategy configuration."""
    canonical = json.dumps(config_dict, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SignalContract:
    signal_id: str
    strategy_id: str
    strategy_version: str
    exchange: str
    symbol: str
    instrument_id: str | None
    timeframe: str
    side: SignalSide
    entry_price_paise: int | None
    stop_loss_paise: int | None
    target_price_paise: int | None
    score: Decimal | None
    data_quality: DataQuality
    execution_mode: ExecutionMode
    generated_at_ist: datetime
    data_asof_ist: datetime
    valid_until_ist: datetime | None
    source_hash: str | None
    configuration_hash: str
    explanation: str | None = None

    def __post_init__(self) -> None:
        if not self.signal_id or not self.signal_id.strip():
            raise ValueError("Missing signal ID")
        if not self.strategy_id or not self.strategy_id.strip():
            raise ValueError("Missing strategy ID")
        if not self.strategy_version or not self.strategy_version.strip():
            raise ValueError("Missing strategy version")
        if self.exchange not in {"NSE", "BSE"}:
            raise ValueError(f"Unsupported exchange: {self.exchange}")
        if not self.configuration_hash or not self.configuration_hash.strip():
            raise ValueError("Missing configuration hash")
        if self.generated_at_ist.tzinfo is None or self.data_asof_ist.tzinfo is None:
            raise ValueError("Timestamps must be timezone-aware")
        if self.valid_until_ist is not None and self.valid_until_ist.tzinfo is None:
            raise ValueError("valid_until_ist must be timezone-aware")
        if self.score is not None and not (Decimal("0") <= self.score <= Decimal("100")):
            raise ValueError("Score must be between 0 and 100")

        for label, value in (
            ("entry_price_paise", self.entry_price_paise),
            ("stop_loss_paise", self.stop_loss_paise),
            ("target_price_paise", self.target_price_paise),
        ):
            if value is not None and value <= 0:
                raise ValueError(f"{label} must be positive")

        if (
            self.entry_price_paise is not None
            and self.stop_loss_paise is not None
            and self.target_price_paise is not None
        ):
            if self.side == SignalSide.BUY:
                if not (self.target_price_paise > self.entry_price_paise > self.stop_loss_paise):
                    raise ValueError("BUY signal must satisfy target > entry > stop_loss")
            elif self.side == SignalSide.SELL:
                if not (self.target_price_paise < self.entry_price_paise < self.stop_loss_paise):
                    raise ValueError("SELL signal must satisfy target < entry < stop_loss")


def register_strategy_version(
    conn: sqlite3.Connection,
    strategy_id: str,
    name: str,
    version: str,
    engine_type: str,
    eligibility: str,
    config_dict: dict[str, Any],
) -> str:
    """Idempotently register strategy + immutable version snapshot; return config_hash."""
    now_utc = datetime.now(timezone.utc).isoformat()
    cfg_json = json.dumps(config_dict, sort_keys=True, default=str)
    cfg_hash = compute_config_hash(config_dict)

    conn.execute(
        """
        INSERT INTO strategies (strategy_id, name, version, engine_type, eligibility, config_json, updated_at_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(strategy_id) DO UPDATE SET
            version = excluded.version,
            config_json = excluded.config_json,
            updated_at_utc = excluded.updated_at_utc;
        """,
        (strategy_id, name, version, engine_type, eligibility, cfg_json, now_utc),
    )
    conn.execute(
        """
        INSERT INTO strategy_versions (strategy_id, version, config_hash, config_json, eligibility, created_at_utc)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(strategy_id, version) DO UPDATE SET
            config_hash = excluded.config_hash,
            config_json = excluded.config_json,
            eligibility = excluded.eligibility;
        """,
        (strategy_id, version, cfg_hash, cfg_json, eligibility, now_utc),
    )
    return cfg_hash


def persist_immutable_signal(
    db_path: Path,
    contract: SignalContract,
    initial_status: str,
    data_quality_score: int,
    evidence: dict[str, Any] | None = None,
    rejection_reason: str | None = None,
    event_note: str | None = None,
) -> bool:
    """Persist an immutable SignalContract, initial lifecycle event, and evidence metrics.
    Returns True if inserted, False if signal_id already existed (idempotent).
    """
    now_utc = datetime.now(timezone.utc).isoformat()
    entry_inr = round((contract.entry_price_paise or 0) / 100.0, 2)
    stop_inr = round((contract.stop_loss_paise or 0) / 100.0, 2)
    tgt_inr = round((contract.target_price_paise or 0) / 100.0, 2)
    risk = max(1, (contract.entry_price_paise or 0) - (contract.stop_loss_paise or 0))
    rr = round(abs((contract.target_price_paise or 0) - (contract.entry_price_paise or 0)) / risk, 2)
    score_int = int(round(float(contract.score))) if contract.score is not None else 0

    with transaction(db_path, immediate=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM signals WHERE signal_id = ? LIMIT 1;",
            (contract.signal_id,),
        ).fetchone()
        if exists:
            return False

        conn.execute(
            """
            INSERT INTO signals (
                signal_id, symbol, exchange, strategy_id, side, timeframe,
                entry_price, stop_loss, target_price, risk_reward,
                score, data_quality_score, status, rejection_reason,
                data_timestamp_utc, strategy_version, created_at_utc,
                instrument_id, configuration_hash, source_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                contract.signal_id,
                contract.symbol,
                contract.exchange,
                contract.strategy_id,
                contract.side.value,
                contract.timeframe,
                entry_inr,
                stop_inr,
                tgt_inr,
                rr,
                score_int,
                data_quality_score,
                initial_status,
                rejection_reason,
                contract.data_asof_ist.astimezone(timezone.utc).isoformat(),
                contract.strategy_version,
                now_utc,
                contract.instrument_id,
                contract.configuration_hash,
                contract.source_hash,
            ),
        )
        conn.execute(
            """
            INSERT INTO signal_events (signal_id, from_status, to_status, note, created_at_utc)
            VALUES (?, ?, ?, ?, ?);
            """,
            (
                contract.signal_id,
                "GENERATED",
                initial_status,
                event_note or rejection_reason or "Passed signal contract validation",
                now_utc,
            ),
        )
        if evidence:
            for k, v in evidence.items():
                conn.execute(
                    """
                    INSERT INTO signal_evidence (signal_id, metric_name, metric_value, created_at_utc)
                    VALUES (?, ?, ?, ?);
                    """,
                    (contract.signal_id, str(k), json.dumps(v) if not isinstance(v, str) else v, now_utc),
                )
    return True


def record_signal_event(
    db_path: Path,
    signal_id: str,
    from_status: str | None,
    to_status: str,
    note: str = "",
) -> None:
    """Append a lifecycle state transition without mutating the original signal."""
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO signal_events (signal_id, from_status, to_status, note, created_at_utc)
            VALUES (?, ?, ?, ?, ?);
            """,
            (signal_id, from_status, to_status, note, datetime.now(timezone.utc).isoformat()),
        )


ALLOWED_SIGNAL_TRANSITIONS: dict[str, set[str]] = {
    "GENERATED": {"VALIDATED", "APPROVED", "REJECTED", "EXPIRED"},
    "VALIDATED": {"APPROVED", "REJECTED", "EXECUTED", "EXPIRED"},
    "APPROVED": {"EXECUTED", "REJECTED", "EXPIRED"},
}


def transition_signal_status(
    db_path: Path,
    signal_id: str,
    to_status: str,
    note: str = "",
) -> tuple[bool, str]:
    """Validate and record a signal lifecycle transition without mutating signal parameters."""
    target = to_status.strip().upper()
    with transaction(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT signal_id, symbol, status FROM signals WHERE signal_id = ?;",
            (signal_id,),
        ).fetchone()
        if not row:
            return False, f"Signal '{signal_id}' not found."
        current = str(row["status"]).upper()
        if current == target:
            return True, f"Signal {signal_id} ({row['symbol']}) is already {target}."
        allowed = ALLOWED_SIGNAL_TRANSITIONS.get(current, set())
        if target not in allowed:
            return False, f"Cannot transition signal {signal_id} from {current} to {target}."

        now_utc = datetime.now(timezone.utc).isoformat()
        if target == "REJECTED" and note:
            conn.execute(
                "UPDATE signals SET status = ?, rejection_reason = ? WHERE signal_id = ?;",
                (target, note, signal_id),
            )
        else:
            conn.execute("UPDATE signals SET status = ? WHERE signal_id = ?;", (target, signal_id))
        conn.execute(
            """
            INSERT INTO signal_events (signal_id, from_status, to_status, note, created_at_utc)
            VALUES (?, ?, ?, ?, ?);
            """,
            (signal_id, current, target, note or f"Transitioned to {target}", now_utc),
        )
    return True, f"Signal {signal_id} ({row['symbol']}) transitioned: {current} -> {target}."
