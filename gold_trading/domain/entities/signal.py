"""Signal entity — pre-computed Python signal before LLM validation."""
from __future__ import annotations
from dataclasses import dataclass
from .trade import TradeAction


@dataclass(frozen=True)
class Signal:
    score: int           # signed integer, e.g. +7 = strong BUY, -5 = strong SELL
    action: TradeAction  # BUY / SELL / HOLD derived from score vs threshold
    regime: str          # "TRENDING_UP" | "TRENDING_DOWN" | "RANGING" | "UNKNOWN"
    htf_bias: str        # "BULLISH" | "BEARISH" | "NEUTRAL"
    threshold: int       # score needed to pass

    @property
    def passed_threshold(self) -> bool:
        if self.action == TradeAction.BUY:
            return self.score >= self.threshold
        if self.action == TradeAction.SELL:
            return self.score <= -self.threshold
        return True

    @property
    def strength(self) -> str:
        abs_score = abs(self.score)
        if abs_score >= 7:
            return "VERY STRONG"
        if abs_score >= 5:
            return "STRONG"
        if abs_score >= 3:
            return "MODERATE"
        return "WEAK"
