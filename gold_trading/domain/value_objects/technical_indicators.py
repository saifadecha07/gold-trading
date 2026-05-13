"""TechnicalIndicators value object — all indicator values for one timeframe."""
from __future__ import annotations
from dataclasses import dataclass, field


@dataclass(frozen=True)
class TechnicalIndicators:
    interval: str
    # Price
    close: float = 0.0
    open_: float = 0.0
    high: float = 0.0
    low: float = 0.0
    # Trend
    ema_14: float = 0.0
    ema_30: float = 0.0
    ma_signal: int = 0    # +1 bullish, -1 bearish
    # Momentum
    rsi: float = 50.0
    macd_line: float = 0.0
    macd_signal: float = 0.0
    macd_histogram: float = 0.0
    roc_14: float = 0.0
    # Volatility
    bb_upper: float = 0.0
    bb_mid: float = 0.0
    bb_lower: float = 0.0
    atr_14: float = 0.0
    spread: float = 0.0
    avg_spread: float = 0.0
    # Structure
    fibo_50: float = 0.0
    fibo_61_8: float = 0.0

    @classmethod
    def from_dict(cls, d: dict, interval: str) -> "TechnicalIndicators":
        return cls(
            interval=interval,
            close=float(d.get("Close", 0)),
            open_=float(d.get("Open", 0)),
            high=float(d.get("High", 0)),
            low=float(d.get("Low", 0)),
            ema_14=float(d.get("EMA_14", 0)),
            ema_30=float(d.get("EMA_30", 0)),
            ma_signal=int(d.get("MA_Signal", 0)),
            rsi=float(d.get("RSI", 50)),
            macd_line=float(d.get("MACD_Line", 0)),
            macd_signal=float(d.get("MACD_Signal", 0)),
            macd_histogram=float(d.get("MACD_Histogram", 0)),
            roc_14=float(d.get("ROC_14", 0)),
            bb_upper=float(d.get("BB_Upper", 0)),
            bb_mid=float(d.get("BB_Mid", 0)),
            bb_lower=float(d.get("BB_Lower", 0)),
            atr_14=float(d.get("ATR_14", 0)),
            spread=float(d.get("Spread", 0)),
            avg_spread=float(d.get("Avg_Spread", 0)),
            fibo_50=float(d.get("Fibo_50", 0)),
            fibo_61_8=float(d.get("Fibo_61_8", 0)),
        )
