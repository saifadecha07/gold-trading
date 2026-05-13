"""Port — abstract portfolio repository."""
from __future__ import annotations
from abc import ABC, abstractmethod
from ..entities.portfolio import Portfolio


class IPortfolioRepository(ABC):
    @abstractmethod
    def get(self) -> Portfolio:
        """Return current portfolio state."""

    @abstractmethod
    def update_cash(self, new_balance: float) -> None:
        """Persist updated cash balance."""
