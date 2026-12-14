"""Engine 1: Cash Swing Breakout & Relative Strength Scanner."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection, transaction
from iqts.engines.regime import RegimeAssessment, assess_market_regime
from iqts.indicators.technical import (
    atr,
    ema,
    prior_donchian_high,
    relative_strength_excess,
    relative_volume,
)
from iqts.universe.security_master import list_instruments, resolve_symbol


@dataclass(frozen=True)
class SwingCandidate:
    signal_id: str
    symbol: str
    exchange: str
    entry: float
    stop_loss: float
    target: float
    risk_reward: float
    score: int
    classification: str
    data_quality_score: int
    rs_126_pct: float
    rel_volume: float
    regime: str
    status: str
    rejection_reason: str | None
    data_timestamp_utc: str
    provider: str


def _classify_score(score: int) -> str:
    if score >= 85:
        return "STRONG"
    if score >= 70:
        return "GOOD"
    if score >= 55:
        return "WATCHLIST"
    return "REJECT"


def _ensure_strategy_row(db_path: Path, strategy_id: str, cfg_dict: dict[str, Any]) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    with transaction(db_path) as conn:
        conn.execute(
            """
            INSERT INTO strategies (strategy_id, name, version, engine_type, eligibility, config_json, updated_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(strategy_id) DO UPDATE SET
                config_json = excluded.config_json,
                updated_at_utc = excluded.updated_at_utc;
            """,
            (
                strategy_id,
                "Swing Breakout & RS",
                "1.0.0",
                "SWING",
                "PAPER_ELIGIBLE",
                json.dumps(cfg_dict),
                now_utc,
            ),
        )


def _next_signal_id(db_path: Path) -> str:
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    prefix = f"IQTS-{today_str}-"
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM signals WHERE signal_id LIKE ?;",
            (f"{prefix}%",),
        ).fetchone()
        seq = int(row[0]) + 1
    finally:
        conn.close()
    return f"{prefix}{seq:05d}"


def run_swing_scan(
    db_path: Path,
    strategy_cfg: dict[str, Any] | None = None,
    persist_signals: bool = True,
) -> tuple[RegimeAssessment, list[SwingCandidate]]:
    """Run the Swing Breakout + 126d Relative Strength scanner across the liquid universe."""
    scfg = strategy_cfg or {}
    benchmark_sym = str(scfg.get("benchmark", "NIFTY50"))
    ema_fast_p = int(scfg.get("ema_fast", 50))
    ema_slow_p = int(scfg.get("ema_slow", 200))
    breakout_p = int(scfg.get("breakout_period", 20))
    atr_p = int(scfg.get("atr_period", 14))
    atr_mult = float(scfg.get("atr_stop_multiplier", 2.0))
    rr_ratio = float(scfg.get("reward_risk_ratio", 3.0))
    vol_mult = float(scfg.get("volume_multiplier", 1.5))
    rs_days = int(scfg.get("rs_lookback_days", 126))
    min_score = int(scfg.get("min_score", 70))

    regime_info = assess_market_regime(db_path, benchmark_symbol=benchmark_sym)
    bench_inst = resolve_symbol(db_path, benchmark_sym)
    bench_series = load_daily_series(db_path, bench_inst.instrument_id, limit=260) if bench_inst else None

    if persist_signals:
        _ensure_strategy_row(db_path, "swing_breakout_v1", scfg)

    candidates: list[SwingCandidate] = []
    for inst in list_instruments(db_path, liquid_only=True):
        if inst.instrument_type == "INDEX":
            continue
        series = load_daily_series(db_path, inst.instrument_id, limit=260)
        if series is None or len(series.closes) < max(ema_slow_p, rs_days + 1):
            continue

        c = series.closes[-1]
        e50 = ema(series.closes, ema_fast_p)
        e200 = ema(series.closes, ema_slow_p)
        prev_20_hi = prior_donchian_high(series.highs, breakout_p)
        atr14 = atr(series.highs, series.lows, series.closes, atr_p)
        rvol = relative_volume(series.volumes, breakout_p)
        rs_excess = (
            relative_strength_excess(series.closes, bench_series.closes, rs_days)
            if bench_series is not None
            else None
        )

        if None in (e50, e200, prev_20_hi, atr14, rvol) or atr14 <= 0:
            continue

        assert e50 is not None and e200 is not None and prev_20_hi is not None and atr14 is not None and rvol is not None
        stop = round(c - atr_mult * atr14, 2)
        risk_share = c - stop
        if risk_share <= 0:
            continue
        target = round(c + rr_ratio * risk_share, 2)

        # 100-point Signal Quality Score (Section 5.5)
        score = 0
        if regime_info.regime == "BULLISH":
            score += 15
        elif regime_info.regime == "SIDEWAYS":
            score += 7

        rs_pct = round((rs_excess or 0.0) * 100.0, 2)
        if rs_excess is not None and rs_excess > 0.05:
            score += 20
        elif rs_excess is not None and rs_excess > 0:
            score += 12

        if c > e50 and e50 > e200:
            score += 20
        elif c > e50:
            score += 10

        breakout_ok = c > prev_20_hi
        if breakout_ok:
            score += 15

        if rvol >= vol_mult:
            score += 10
        elif rvol >= 1.1:
            score += 5

        score += 10  # 3R setup
        if series.min_quality_score >= 90:
            score += 10
        elif series.min_quality_score >= 70:
            score += 5

        reasons: list[str] = []
        if regime_info.regime not in {"BULLISH", "SIDEWAYS"}:
            reasons.append(f"REGIME_{regime_info.regime}")
        if not (c > e50 and e50 > e200):
            reasons.append("TREND_FILTER_FAILED")
        if not breakout_ok:
            reasons.append("NO_20D_BREAKOUT")
        if rvol < vol_mult:
            reasons.append("LOW_RELATIVE_VOLUME")
        if score < min_score:
            reasons.append(f"SCORE_BELOW_{min_score}")
        if series.min_quality_score < 70:
            reasons.append("LOW_DATA_QUALITY")

        status = "VALIDATED" if not reasons else "REJECTED"
        rejection_reason = ", ".join(reasons) if reasons else None
        sig_id = _next_signal_id(db_path) if persist_signals else f"DRY-{inst.instrument_id}"

        cand = SwingCandidate(
            signal_id=sig_id,
            symbol=series.symbol,
            exchange=series.exchange,
            entry=round(c, 2),
            stop_loss=stop,
            target=target,
            risk_reward=rr_ratio,
            score=score,
            classification=_classify_score(score),
            data_quality_score=series.min_quality_score,
            rs_126_pct=rs_pct,
            rel_volume=round(rvol, 2),
            regime=regime_info.regime,
            status=status,
            rejection_reason=rejection_reason,
            data_timestamp_utc=series.timestamps_utc[-1],
            provider=series.provider,
        )
        candidates.append(cand)

        if persist_signals:
            now_utc = datetime.now(timezone.utc).isoformat()
            with transaction(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO signals (
                        signal_id, symbol, exchange, strategy_id, side, timeframe,
                        entry_price, stop_loss, target_price, risk_reward,
                        score, data_quality_score, status, rejection_reason,
                        data_timestamp_utc, strategy_version, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        cand.signal_id,
                        cand.symbol,
                        cand.exchange,
                        "swing_breakout_v1",
                        "BUY",
                        "1d",
                        cand.entry,
                        cand.stop_loss,
                        cand.target,
                        cand.risk_reward,
                        cand.score,
                        cand.data_quality_score,
                        cand.status,
                        cand.rejection_reason,
                        cand.data_timestamp_utc,
                        "1.0.0",
                        now_utc,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO signal_events (signal_id, from_status, to_status, note, created_at_utc)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (cand.signal_id, "DETECTED", cand.status, cand.rejection_reason or "Passed v0.3 checks", now_utc),
                )

    candidates.sort(key=lambda x: (x.status == "VALIDATED", x.score), reverse=True)
    return regime_info, candidates
