"""Pure domain service — compute TradingSession from current time.

No I/O. Fully unit-testable by injecting `now`.
"""
from __future__ import annotations
from datetime import datetime, timedelta

from ..entities.session import TradingSession, SessionPhase, EmergencyLevel
from ...config import settings


_SESSION_THRESHOLDS = {
    "Asia":     {"alpha": 5, "quota": 3},
    "Europe":   {"alpha": 5, "quota": 3},
    "US":       {"alpha": 8, "quota": 6},
    "Saturday": {"alpha": 4, "quota": 3},
    "Sunday":   {"alpha": 4, "quota": 3},
}

_TZ_THAI_OFFSET = 7 * 3600  # seconds


def _build(
    name: str,
    style: str,
    s_start: datetime,
    s_end: datetime,
    is_weekend: bool,
    now: datetime,
    front_loaded: bool = False,
    front_offset: int = 60,
) -> TradingSession:
    total_s = (s_end - s_start).total_seconds()
    elapsed_s = max(0.0, min((now - s_start).total_seconds(), total_s))
    pct = elapsed_s / max(total_s, 1)
    phase = SessionPhase.ALPHA if pct < 0.6 else SessionPhase.QUOTA

    thr = _SESSION_THRESHOLDS.get(
        name,
        {"alpha": settings.ALPHA_SCORE_THRESHOLD, "quota": settings.QUOTA_SCORE_THRESHOLD},
    )
    score_thr = thr["alpha"] if phase == SessionPhase.ALPHA else thr["quota"]
    remain = (s_end - now).total_seconds() / 60
    elapsed_min = elapsed_s / 60

    if front_loaded:
        w = elapsed_min - front_offset
        if 0 <= w < settings.EMERGENCY_MINUTES:
            w_remain = settings.EMERGENCY_MINUTES - w
            if w_remain < settings.FINAL_EMERGENCY_MINUTES:
                level = EmergencyLevel.FINAL
            elif w_remain < settings.HARD_EMERGENCY_MINUTES:
                level = EmergencyLevel.HARD
            else:
                level = EmergencyLevel.SOFT
        else:
            level = EmergencyLevel.NONE
    else:
        if remain < settings.FINAL_EMERGENCY_MINUTES:
            level = EmergencyLevel.FINAL
        elif remain < settings.HARD_EMERGENCY_MINUTES:
            level = EmergencyLevel.HARD
        elif remain < settings.EMERGENCY_MINUTES:
            level = EmergencyLevel.SOFT
        else:
            level = EmergencyLevel.NONE

    return TradingSession(
        name=name,
        style=style,
        start=s_start,
        end=s_end,
        quota_start=s_start,
        quota_end=s_end,
        quota_group=name,
        is_weekend=is_weekend,
        phase=phase,
        score_threshold=score_thr,
        progress_pct=round(pct * 100, 1),
        elapsed_min=round(elapsed_min, 1),
        remaining_min=round(remain, 1),
        emergency_level=level,
        front_loaded_emergency=front_loaded,
    )


def get_current_session(now: datetime) -> TradingSession | None:
    """Return active TradingSession for `now` (Thai time), or None if market closed."""
    weekday = now.weekday()  # 0=Mon … 6=Sun
    total_min = now.hour * 60 + now.minute
    sv_open = 9 * 60 + 30   # 09:30
    sv_close = 17 * 60 + 30  # 17:30

    # ── Sunday ────────────────────────────────────────────────────────────────
    if weekday == 6:
        if sv_open <= total_min <= sv_close:
            ss = now.replace(hour=9, minute=30, second=0, microsecond=0)
            se = now.replace(hour=17, minute=30, second=59, microsecond=999999)
            return _build("Sunday", "Survival & Micro-Trading", ss, se, True, now,
                          front_loaded=True, front_offset=210)
        return None

    # ── Saturday ──────────────────────────────────────────────────────────────
    if weekday == 5:
        if total_min <= 119:  # 00:00-01:59 continuation of Friday US
            prev = now - timedelta(days=1)
            ss = prev.replace(hour=18, minute=0, second=0, microsecond=0)
            se = now.replace(hour=1, minute=59, second=59, microsecond=999999)
            return _build("US", "News-Driven Intelligence", ss, se, False, now,
                          front_loaded=True, front_offset=240)
        if sv_open <= total_min <= sv_close:
            ss = now.replace(hour=9, minute=30, second=0, microsecond=0)
            se = now.replace(hour=17, minute=30, second=59, microsecond=999999)
            return _build("Saturday", "Survival & Micro-Trading", ss, se, True, now,
                          front_loaded=True, front_offset=210)
        return None

    # ── Tue-Fri 00:00-01:59 = tail of previous day US ─────────────────────────
    if total_min <= 119 and weekday >= 1:
        prev = now - timedelta(days=1)
        ss = prev.replace(hour=18, minute=0, second=0, microsecond=0)
        se = now.replace(hour=1, minute=59, second=59, microsecond=999999)
        return _build("US", "News-Driven Intelligence", ss, se, False, now,
                      front_loaded=True, front_offset=240)

    # ── Weekday regular sessions ───────────────────────────────────────────────
    if 6 * 60 <= total_min <= 11 * 60 + 59:   # Asia 06:00-11:59
        ss = now.replace(hour=6, minute=0, second=0, microsecond=0)
        se = now.replace(hour=11, minute=59, second=59, microsecond=999999)
        return _build("Asia", "Thai Gold Arbitrage & Range", ss, se, False, now,
                      front_loaded=True, front_offset=240)

    if 12 * 60 <= total_min <= 17 * 60 + 59:  # Europe 12:00-17:59
        ss = now.replace(hour=12, minute=0, second=0, microsecond=0)
        se = now.replace(hour=17, minute=59, second=59, microsecond=999999)
        return _build("Europe", "Trend Breakout", ss, se, False, now,
                      front_loaded=True, front_offset=60)

    if total_min >= 18 * 60:                   # US 18:00-23:59
        nxt = now + timedelta(days=1)
        ss = now.replace(hour=18, minute=0, second=0, microsecond=0)
        se = nxt.replace(hour=1, minute=59, second=59, microsecond=999999)
        return _build("US", "News-Driven Intelligence", ss, se, False, now,
                      front_loaded=True, front_offset=240)

    return None  # 02:00-05:59 or Monday 00:00-05:59 — market closed
