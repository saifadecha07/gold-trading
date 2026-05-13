"""Pure domain service — SL/TP calculation.

No I/O. Injected config constants make it testable with any values.
"""
from __future__ import annotations
from ..entities.trade import TradeAction


_SL_TP_BY_SESSION: dict[str, tuple[float, float]] = {
    "Asia":     (0.8, 1.2),
    "Europe":   (1.0, 1.5),
    "US":       (1.0, 2.0),
    "Saturday": (0.8, 1.2),
    "Sunday":   (0.8, 1.2),
}
_SL_TP_DEFAULT = (1.0, 1.5)


def compute_sl_tp(
    action: TradeAction,
    price: float,
    atr: float,
    session_name: str | None,
    min_sl_distance: float,
    min_tp_distance: float,
) -> tuple[float, float]:
    """Return (stop_loss_price, take_profit_price) based on ATR and session."""
    sl_mult, tp_mult = _SL_TP_BY_SESSION.get(session_name or "", _SL_TP_DEFAULT)
    if action == TradeAction.BUY:
        sl = round(price - max(atr * sl_mult, min_sl_distance), 2)
        tp = round(price + max(atr * tp_mult, min_tp_distance), 2)
    elif action == TradeAction.SELL:
        sl = round(price + max(atr * sl_mult, min_sl_distance), 2)
        tp = round(price - max(atr * tp_mult, min_tp_distance), 2)
    else:
        sl, tp = 0.0, 0.0
    return sl, tp


def adjust_sl_round_number(
    sl: float,
    action: TradeAction,
    round_unit: float = 100,
    buffer: float = 20,
    shift: float = 30,
) -> float:
    """Move SL away from psychological round numbers."""
    nearest = round(sl / round_unit) * round_unit
    if abs(sl - nearest) <= buffer:
        sl = round(sl - shift, 2) if action == TradeAction.BUY else round(sl + shift, 2)
    return sl
