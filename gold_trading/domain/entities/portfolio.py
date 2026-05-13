"""Portfolio entity — current financial state."""
from __future__ import annotations
from dataclasses import dataclass


@dataclass(frozen=True)
class Portfolio:
    cash_balance: float
    total_gold: float        # บาทน้ำหนัก
    avg_cost: float          # ราคาเฉลี่ยต้นทุน THB/บาทน้ำหนัก
    gold_value_thb: float    # มูลค่าทองปัจจุบัน (ราคา × น้ำหนัก)
    total_value_thb: float   # cash + gold_value

    @property
    def has_position(self) -> bool:
        return self.total_gold > 1e-6

    @property
    def unrealized_pnl(self) -> float:
        return self.gold_value_thb - (self.avg_cost * self.total_gold)

    def available_cash(self, buffer: float = 0) -> float:
        return max(0.0, self.cash_balance - buffer)
