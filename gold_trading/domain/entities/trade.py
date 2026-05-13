"""Trade entity — immutable record of one trading decision."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class TradeAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


@dataclass(frozen=True)
class Trade:
    action: TradeAction
    trade_amount_thb: float
    stop_loss_price: float
    take_profit_price: float
    confidence_score: float
    reasoning: str
    timestamp: datetime = field(default_factory=datetime.utcnow)
    id: int | None = None
    log_price: float | None = None

    def is_active(self) -> bool:
        return self.action in (TradeAction.BUY, TradeAction.SELL)

    @classmethod
    def hold(cls, reasoning: str, confidence: float = 0.0) -> "Trade":
        return cls(
            action=TradeAction.HOLD,
            trade_amount_thb=0,
            stop_loss_price=0,
            take_profit_price=0,
            confidence_score=confidence,
            reasoning=reasoning,
        )

    def to_dict(self) -> dict:
        return {
            "action": self.action.value,
            "trade_amount_thb": self.trade_amount_thb,
            "stop_loss_price": self.stop_loss_price,
            "take_profit_price": self.take_profit_price,
            "confidence_score": self.confidence_score,
            "reasoning": self.reasoning,
            "timestamp": self.timestamp.isoformat(),
        }
