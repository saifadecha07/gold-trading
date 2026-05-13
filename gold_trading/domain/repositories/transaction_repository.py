"""Port — abstract transaction repository (user-recorded actual trades)."""
from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime


class ITransactionRepository(ABC):
    @abstractmethod
    def count_session_trades(self, session_start: datetime, session_end: datetime) -> int:
        """Count BUY+SELL transactions within session window."""

    @abstractmethod
    def get_session_pnl(self, session_start: datetime, avg_cost: float) -> float:
        """Realized P&L since session_start."""

    @abstractmethod
    def get_daily_pnl(self, day_start: datetime, avg_cost: float) -> float:
        """Realized P&L since day_start."""

    @abstractmethod
    def get_portfolio_state(self) -> dict:
        """Return {total_gold, avg_cost, gold_value_thb} from transactions."""

    @abstractmethod
    def get_recent_win_rate(self, n: int, cutoff: datetime) -> float | None:
        """Win rate from last n BUY-SELL pairs since cutoff."""

    @abstractmethod
    def get_consecutive_sl_count(self, session_start: datetime) -> int:
        """Count consecutive SL hits in current session."""
