"""GoldPrice value object (ฮั่วเซ่งเฮง 96.5%)."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class GoldPrice:
    buy: float
    sell: float
    diff: float
    updated: str

    @property
    def spread(self) -> float:
        return round(self.sell - self.buy, 2)

    def is_spread_acceptable(self, limit_thb: float) -> bool:
        return self.spread <= limit_thb
