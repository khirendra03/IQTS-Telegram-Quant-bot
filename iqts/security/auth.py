"""Telegram user-ID allowlist, rate limiting, and command authorization checks."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from iqts.core.config import IQTSConfig
from iqts.database.connection import transaction

READ_ONLY_COMMANDS = frozenset({
    "/start", "/help", "/status", "/regime", "/momentum", "/top10",
    "/intraday", "/fundamentals", "/sentiment", "/ranker",
    "/portfolio", "/positions", "/pnl", "/risk", "/journal",
    "/calendar", "/universe", "/settings", "/logs", "/health", "/backtest",
})
RESEARCH_WRITE_COMMANDS = frozenset({"/syncdata", "/swing", "/scan", "/news", "/importudiff", "/importbse"})
PORTFOLIO_WRITE_COMMANDS = frozenset({"/paperbuy", "/papersell", "/backup"})


class UserRateLimiter:
    """Simple per-user command cooldown tracker."""

    def __init__(self, cooldown_seconds: float = 1.0) -> None:
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._last_seen: dict[int, float] = {}

    def check_and_record(self, user_id: int, now: float | None = None) -> bool:
        """Return True if allowed, False if rate-limited."""
        if self.cooldown_seconds <= 0.0:
            return True
        ts = time.monotonic() if now is None else now
        prev = self._last_seen.get(user_id)
        if prev is not None and (ts - prev) < self.cooldown_seconds:
            return False
        self._last_seen[user_id] = ts
        return True


def is_authorized_user(user_id: int | None, cfg: IQTSConfig) -> bool:
    """Return True iff user_id is in the numeric allowlist."""
    if user_id is None:
        return False
    return int(user_id) in cfg.allowed_user_ids


def is_command_allowed(
    command: str,
    user_id: int | None,
    cfg: IQTSConfig,
    rate_limiter: UserRateLimiter | None = None,
    chat_type: str | None = "private",
) -> tuple[bool, str]:
    """Check user allowlist, private-chat boundary, rate limit, and read-only mode."""
    if not is_authorized_user(user_id, cfg):
        return False, "UNAUTHORIZED_USER"

    if chat_type is not None and chat_type.lower() != "private":
        return False, "PRIVATE_CHAT_ONLY"

    if rate_limiter is not None and user_id is not None:
        if not rate_limiter.check_and_record(int(user_id)):
            return False, "RATE_LIMITED"

    normalized = command.split("@")[0].strip().lower()
    if cfg.read_only_mode:
        blocked = (
            RESEARCH_WRITE_COMMANDS
            | PORTFOLIO_WRITE_COMMANDS
            | {c.lower() for c in cfg.restricted_commands}
        )
        allowed_ro = READ_ONLY_COMMANDS | {c.lower() for c in cfg.read_only_commands}
        if normalized in blocked or normalized not in allowed_ro:
            return False, "READ_ONLY_MODE_RESTRICTED"

    return True, "ALLOWED"


def record_audit_event(
    db_path: Path,
    actor_user_id: int | None,
    action: str,
    status: str,
    details: str = "",
) -> None:
    """Persist an authorization or system audit entry in SQLite."""
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO audit_log (actor_user_id, action, status, details, created_at_utc)
            VALUES (?, ?, ?, ?, ?);
            """,
            (
                actor_user_id,
                action,
                status,
                details,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
