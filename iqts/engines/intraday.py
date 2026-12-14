"""Engine 2: Intraday ORB & VWAP Research Scanner (RESEARCH_ONLY)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any

from iqts.data.calendar import IST
from iqts.data.reader import load_intraday_series
from iqts.indicators.intraday import opening_range, session_vwap
from iqts.indicators.technical import atr, ema, relative_volume
from iqts.universe.security_master import list_instruments


@dataclass(frozen=True)
class IntradayCandidate:
    symbol: str
    exchange: str
    timeframe: str
    setup_type: str  # ORB_LONG, VWAP_EMA_CONTINUATION
    entry: float
    stop_loss: float
    target: float
    vwap: float
    or_high: float
    or_low: float
    rel_volume: float
    status: str  # RESEARCH_SIGNAL, REJECTED
    eligibility: str  # Always RESEARCH_ONLY
    rejection_reason: str | None
    bar_timestamp_ist: str
    provider: str


def _parse_hhmm(raw: str) -> time:
    hh, mm = raw.strip().split(":")
    return time(int(hh), int(mm))


def run_intraday_scan(
    db_path: Path,
    timeframe: str = "5m",
    strategy_cfg: dict[str, Any] | None = None,
    allow_demo: bool = False,
) -> list[IntradayCandidate]:
    """Scan liquid equities for Intraday ORB + VWAP setups (strictly RESEARCH_ONLY)."""
    cfg = strategy_cfg or {}
    or_minutes = int(cfg.get("opening_range_minutes", 15))
    vol_mult = float(cfg.get("volume_multiplier", 1.5))
    atr_mult = float(cfg.get("atr_stop_multiplier", 1.5))
    rr_ratio = float(cfg.get("reward_risk_ratio", 2.0))
    cutoff_t = _parse_hhmm(str(cfg.get("cutoff_ist_hhmm", "15:00")))

    candidates: list[IntradayCandidate] = []
    for inst in list_instruments(db_path, liquid_only=True):
        if inst.instrument_type == "INDEX":
            continue
        s = load_intraday_series(
            db_path, inst.instrument_id, timeframe=timeframe, limit=150, allow_demo=allow_demo
        )
        if s is None or len(s.closes) < 25:
            continue

        c = s.closes[-1]
        vwap_val = session_vwap(s.timestamps_utc, s.highs, s.lows, s.closes, s.volumes)
        or_bounds = opening_range(s.timestamps_utc, s.highs, s.lows, range_minutes=or_minutes)
        e9 = ema(s.closes, 9)
        e21 = ema(s.closes, 21)
        atr14 = atr(s.highs, s.lows, s.closes, 14)
        rvol = relative_volume(s.volumes, 10)

        if None in (vwap_val, or_bounds, e9, e21, atr14, rvol) or atr14 <= 0:
            continue

        assert vwap_val is not None and or_bounds is not None and e9 is not None and e21 is not None
        assert atr14 is not None and rvol is not None
        or_hi, or_lo = or_bounds

        latest_ist = datetime.fromisoformat(s.timestamps_utc[-1]).astimezone(IST)
        reasons: list[str] = []
        if latest_ist.time() >= cutoff_t:
            reasons.append("NO_NEW_ENTRIES_NEAR_CLOSE")

        orb_ok = c > or_hi and c > vwap_val and rvol >= vol_mult
        cont_ok = c > vwap_val and e9 > e21 and rvol >= 1.2

        if orb_ok:
            setup_type = "ORB_LONG"
        elif cont_ok:
            setup_type = "VWAP_EMA_CONTINUATION"
        else:
            setup_type = "NONE"
            reasons.append("NO_INTRADAY_SETUP")

        stop = round(max(or_lo, c - atr_mult * atr14), 2)
        if stop >= c:
            stop = round(c - atr_mult * atr14, 2)
        risk_share = c - stop
        if risk_share <= 0:
            continue
        target = round(c + rr_ratio * risk_share, 2)

        if s.min_quality_score < 70:
            reasons.append("LOW_DATA_QUALITY")

        status = "RESEARCH_SIGNAL" if not reasons else "REJECTED"
        candidates.append(
            IntradayCandidate(
                symbol=s.symbol,
                exchange=s.exchange,
                timeframe=timeframe,
                setup_type=setup_type,
                entry=round(c, 2),
                stop_loss=stop,
                target=target,
                vwap=round(vwap_val, 2),
                or_high=round(or_hi, 2),
                or_low=round(or_lo, 2),
                rel_volume=round(rvol, 2),
                status=status,
                eligibility="RESEARCH_ONLY",
                rejection_reason=", ".join(reasons) if reasons else None,
                bar_timestamp_ist=latest_ist.strftime("%Y-%m-%d %H:%M IST"),
                provider=s.provider,
            )
        )

    candidates.sort(key=lambda x: (x.status == "RESEARCH_SIGNAL", x.rel_volume), reverse=True)
    return candidates
