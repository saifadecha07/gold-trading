"""Pure domain service — derive trading signal score from indicators.

No I/O. Accepts value objects, returns Signal entity.
"""
from __future__ import annotations
from ..entities.signal import Signal
from ..entities.trade import TradeAction
from ..value_objects.technical_indicators import TechnicalIndicators
from ..value_objects.macro_data import MacroData


def derive_signal(
    row_30m: TechnicalIndicators,
    row_5m: TechnicalIndicators | None,
    macro: MacroData,
    session_name: str,
    htf_bias: str,
    news_score: int,
    score_threshold: int,
    regime: str = "UNKNOWN",
) -> Signal:
    """Compute net score and return Signal.  Pure function — same inputs → same output."""
    score = 0

    # ── RSI ───────────────────────────────────────────────────────────────────
    rsi_wt = 1.5 if session_name in ("Saturday", "Sunday") else 1.0
    if htf_bias == "BULLISH":
        rsi_wt *= 1.2
    elif htf_bias == "BEARISH":
        rsi_wt *= 0.8

    rsi = row_30m.rsi
    if rsi < 30:
        score += round(2 * rsi_wt)
    elif rsi < 40:
        score += round(1 * rsi_wt)
    elif rsi > 70:
        score -= round(2 * rsi_wt)
    elif rsi > 60:
        score -= round(1 * rsi_wt)

    # ── EMA trend ─────────────────────────────────────────────────────────────
    score += row_30m.ma_signal  # +1 bullish, -1 bearish

    # ── MACD ──────────────────────────────────────────────────────────────────
    macd_wt = 1.8 if session_name == "US" else 1.0
    if row_30m.macd_histogram > 0:
        score += round(1 * macd_wt)
    elif row_30m.macd_histogram < 0:
        score -= round(1 * macd_wt)

    # ── Bollinger Bands ───────────────────────────────────────────────────────
    close = row_30m.close
    if close <= row_30m.bb_lower:
        score += 1
    elif close >= row_30m.bb_upper:
        score -= 1

    # ── Momentum / ROC ───────────────────────────────────────────────────────
    if row_30m.roc_14 > 0.5:
        score += 1
    elif row_30m.roc_14 < -0.5:
        score -= 1

    # ── Macro: DXY ───────────────────────────────────────────────────────────
    if isinstance(macro.roc_dxy, float):
        if macro.roc_dxy > 0.3:
            score -= 1  # strong DXY → gold down
        elif macro.roc_dxy < -0.3:
            score += 1

    # ── News sentiment ───────────────────────────────────────────────────────
    score += news_score

    # ── Ranging penalty ──────────────────────────────────────────────────────
    if regime == "RANGING" and abs(score) < 2:
        score = 0  # flatten weak signals in sideways market

    if score >= score_threshold:
        action = TradeAction.BUY
    elif score <= -score_threshold:
        action = TradeAction.SELL
    else:
        action = TradeAction.HOLD

    return Signal(
        score=score,
        action=action,
        regime=regime,
        htf_bias=htf_bias,
        threshold=score_threshold,
    )
