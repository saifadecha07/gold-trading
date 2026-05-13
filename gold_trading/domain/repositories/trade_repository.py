"""Port — abstract trade repository."""
from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime
from ..entities.trade import Trade


class ITradeRepository(ABC):
    @abstractmethod
    def save(self, trade: Trade) -> int:
        """Persist trade, return assigned id."""

    @abstractmethod
    def get_recent(self, limit: int = 10) -> list[Trade]:
        """Return most recent trades, newest first."""

    @abstractmethod
    def get_last_buy(self) -> Trade | None:
        """Return latest BUY trade or None."""

    @abstractmethod
    def get_last_sl_hit_time(self) -> datetime | None:
        """Return timestamp of most recent SL-hit (action=SELL, reasoning contains 'SL')."""
