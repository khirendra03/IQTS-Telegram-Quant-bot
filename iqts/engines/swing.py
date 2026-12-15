"""Engine 1: Cash Swing Breakout & Relative Strength Scanner (Audited v0.3.1)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from iqts.data.calendar import IST, latest_expected_trading_date
from iqts.data.reader import load_daily_series
from iqts.database.connection import get_connection, transaction
from iqts.engines.regime import RegimeAssessment, assess_market_regime
from iqts.indicators.technical import (
    atr,
    date_aligned_relative_strength,
    ema,
    prior_donchian_high,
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
    rs_126_pct: float | None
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
                "1.1.0",
                "SWING",
                "PAPER_ELIGIBLE",
                json.dumps(cfg_dict),
                now_utc,
            ),
        )


def _generate_signal_id() -> str:
    today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"IQTS-{today_str}-{uuid.uuid4().hex[:8].upper()}"


def _find_existing_signal_id(db_path: Path, symbol: str, strategy_id: str, data_ts: str) -> str | None:
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT signal_id FROM signals
            WHERE symbol = ? AND strategy_id = ? AND data_timestamp_utc = ?
            LIMIT 1;
            """,
            (symbol, strategy_id, data_ts),
        ).fetchone()
    finally:
        conn.close()
    return str(row["signal_id"]) if row else None


def run_swing_scan(
    db_path: Path,
    strategy_cfg: dict[str, Any] | None = None,
    holidays: dict[str, str] | None = None,
    persist_signals: bool = True,
    allow_demo: bool = False,
    reference_dt: datetime | None = None,
) -> tuple[RegimeAssessment, list[SwingCandidate]]:
    """Run the audited Swing Breakout + Date-Aligned 126d Relative Strength scanner."""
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
    max_staleness_days = int(scfg.get("max_staleness_days", 3))

    regime_info = assess_market_regime(db_path, benchmark_symbol=benchmark_sym, allow_demo=allow_demo)
    bench_inst = resolve_symbol(db_path, benchmark_sym)
    bench_series = (
        load_daily_series(db_path, bench_inst.instrument_id, limit=260, allow_demo=allow_demo)
        if bench_inst
        else None
    )
    expected_td = latest_expected_trading_date(ref_dt=reference_dt, holidays=holidays)

    if persist_signals:
        _ensure_strategy_row(db_path, "swing_breakout_v1", scfg)

    candidates: list[SwingCandidate] = []
    for inst in list_instruments(db_path, liquid_only=True):
        if inst.instrument_type == "INDEX":
            continue
        series = load_daily_series(db_path, inst.instrument_id, limit=260, allow_demo=allow_demo)
        if series is None or len(series.closes) < max(ema_slow_p, rs_days + 1):
            continue

        c = series.closes[-1]
        e50 = ema(series.closes, ema_fast_p)
        e200 = ema(series.closes, ema_slow_p)
        prev_20_hi = prior_donchian_high(series.highs, breakout_p)
        atr14 = atr(series.highs, series.lows, series.closes, atr_p)
        rvol = relative_volume(series.volumes, breakout_p)

        rs_excess = (
            date_aligned_relative_strength(
                series.timestamps_utc,
                series.closes,
                bench_series.timestamps_utc,
                bench_series.closes,
                rs_days,
            )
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

        # Freshness check
        latest_bar_date = datetime.fromisoformat(series.timestamps_utc[-1]).astimezone(IST).date()
        age_days = (expected_td - latest_bar_date).days
        is_fresh = 0 <= age_days <= max_staleness_days

        # 100-point Signal Quality Score (no unconditional 3R bonus)
        score = 0
        if regime_info.regime == "BULLISH":
            score += 15
        elif regime_info.regime == "SIDEWAYS":
            score += 7

        rs_pct = round(rs_excess * 100.0, 2) if rs_excess is not None else None
        if rs_excess is not None:
            if rs_excess > 0.05:
                score += 20
            elif rs_excess > 0:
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

        # Volatility / stop-distance quality (10 pts max, replaces unconditional 3R points)
        atr_pct = (atr14 / c) * 100.0 if c > 0 else 99.0
        if 1.0 <= atr_pct <= 4.5:
            score += 10
        elif atr_pct <= 6.5:
            score += 5

        if series.min_quality_score >= 90:
            score += 10
        elif series.min_quality_score >= 70:
            score += 5

        reasons: list[str] = []
        if age_days < 0:
            reasons.append("FUTURE_BAR_TIMESTAMP")
        elif not is_fresh:
            reasons.append("STALE_DATA")
        if rs_excess is None:
            reasons.append("BENCHMARK_RS_UNAVAILABLE")
        elif rs_excess <= 0:
            reasons.append("NEGATIVE_RELATIVE_STRENGTH")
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
        existing_id = (
            _find_existing_signal_id(db_path, series.symbol, "swing_breakout_v1", series.timestamps_utc[-1])
            if persist_signals
            else None
        )
        sig_id = existing_id or (_generate_signal_id() if persist_signals else f"DRY-{inst.instrument_id}")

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

        if persist_signals and existing_id is None:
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
                        "1.1.0",
                        now_utc,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO signal_events (signal_id, from_status, to_status, note, created_at_utc)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (cand.signal_id, "DETECTED", cand.status, cand.rejection_reason or "Passed v0.3.1 checks", now_utc),
                )

    candidates.sort(key=lambda x: (x.status == "VALIDATED", x.score), reverse=True)
    return regime_info, candidates
