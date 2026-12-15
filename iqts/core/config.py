"""Configuration loader and safety validator for IQTS."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from iqts.core.runtime import resolve_runtime_paths

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*args: Any, **kwargs: Any) -> bool:
        return False


@dataclass(frozen=True)
class IQTSConfig:
    app_name: str
    version: str
    timezone: str
    live_execution_enabled: bool
    telegram_bot_token: str
    allowed_user_ids: frozenset[int]
    db_path: Path
    backup_dir: Path
    android_backup_dir: Path
    log_dir: Path
    read_only_mode: bool
    termux_notifications: bool
    runtime_env: str = "LOCAL"
    rate_limit_seconds: float = 1.0
    heartbeat_interval_minutes: int = 15
    max_local_backups: int = 14
    max_android_backups: int = 30
    google_finance_sheet_csv_url: str = ""
    risk_policy: dict[str, Any] = field(default_factory=dict)
    strategies: dict[str, Any] = field(default_factory=dict)
    notifications: dict[str, Any] = field(default_factory=dict)
    holidays: dict[str, str] = field(default_factory=dict)
    seed_universe: list[dict[str, Any]] = field(default_factory=list)
    read_only_commands: frozenset[str] = field(default_factory=frozenset)
    restricted_commands: frozenset[str] = field(default_factory=frozenset)


def _expand_path(raw: str, default: str) -> Path:
    val = raw.strip() if raw and raw.strip() else default
    return Path(os.path.expanduser(val)).resolve()


def _parse_user_ids(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        ids.add(int(cleaned))
    return frozenset(ids)


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_config(
    config_dir: Path | str = Path("config"),
    env_file: Path | str | None = Path(".env"),
    require_token: bool = False,
) -> IQTSConfig:
    """Load YAML configs and environment variables with strict safety checks."""
    if env_file is not None and Path(env_file).exists():
        load_dotenv(dotenv_path=Path(env_file), override=False)

    cfg_root = Path(config_dir)
    settings = _load_yaml(cfg_root / "settings.yaml")
    risk = _load_yaml(cfg_root / "risk.yaml")
    strategies = _load_yaml(cfg_root / "strategies.yaml")
    notifications = _load_yaml(cfg_root / "notifications.yaml")
    holidays_doc = _load_yaml(cfg_root / "holidays.yaml")
    universe_doc = _load_yaml(cfg_root / "universe.yaml")

    app_sec = settings.get("app", {})
    mkt_sec = settings.get("markets", {})
    tg_sec = settings.get("telegram", {})

    if bool(app_sec.get("live_execution_enabled", False)):
        raise ValueError("Live execution must remain disabled in IQTS.")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if require_token and (not token or token == "replace_with_your_bot_token"):
        raise ValueError("TELEGRAM_BOT_TOKEN is missing or unconfigured.")

    allowed_ids = _parse_user_ids(os.environ.get("TELEGRAM_ALLOWED_USER_IDS", ""))
    if require_token and not allowed_ids:
        raise ValueError("TELEGRAM_ALLOWED_USER_IDS must contain at least one numeric Telegram user ID.")

    rt = resolve_runtime_paths()
    db_path = _expand_path(os.environ.get("IQTS_DB_PATH", ""), str(rt.db_path))
    backup_dir = _expand_path(os.environ.get("IQTS_BACKUP_DIR", ""), str(rt.backup_dir))
    android_backup_dir = _expand_path(
        os.environ.get("IQTS_ANDROID_BACKUP_DIR", ""), str(rt.android_backup_dir)
    )
    log_dir = _expand_path(os.environ.get("IQTS_LOG_DIR", ""), str(rt.log_dir))

    read_only = os.environ.get("IQTS_READ_ONLY_MODE", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    termux_notif = os.environ.get("IQTS_TERMUX_NOTIFICATIONS", "true").strip().lower() in {
        "1", "true", "yes", "on"
    }

    return IQTSConfig(
        app_name=str(app_sec.get("name", "IQTS Telegram Quant Assistant")),
        version=str(app_sec.get("version", "1.1.0")),
        timezone=os.environ.get("IQTS_TIMEZONE", str(app_sec.get("timezone", "Asia/Kolkata"))),
        live_execution_enabled=False,
        telegram_bot_token=token,
        allowed_user_ids=allowed_ids,
        db_path=db_path,
        backup_dir=backup_dir,
        android_backup_dir=android_backup_dir,
        log_dir=log_dir,
        read_only_mode=read_only,
        termux_notifications=termux_notif,
        runtime_env=rt.env_name,
        rate_limit_seconds=float(tg_sec.get("rate_limit_seconds", 1.0)),
        heartbeat_interval_minutes=int(tg_sec.get("heartbeat_interval_minutes", 15)),
        max_local_backups=int(mkt_sec.get("max_local_backups", 14)),
        max_android_backups=int(mkt_sec.get("max_android_backups", 30)),
        google_finance_sheet_csv_url=os.environ.get("GOOGLE_FINANCE_SHEET_CSV_URL", "").strip(),
        risk_policy=risk,
        strategies=strategies,
        notifications=notifications,
        holidays=dict(holidays_doc.get("exchange_holidays", {})),
        seed_universe=list(universe_doc.get("instruments", [])),
        read_only_commands=frozenset(tg_sec.get("read_only_commands", [])),
        restricted_commands=frozenset(tg_sec.get("restricted_commands", [])),
    )
