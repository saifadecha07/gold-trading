"""Port — abstract news cache repository."""
from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime


class INewsCacheRepository(ABC):
    @abstractmethod
    def get(self, key: str) -> tuple[list, datetime] | tuple[None, None]:
        """Return (data, expires) or (None, None) on miss."""

    @abstractmethod
    def set(self, key: str, data: list, expires: datetime) -> None:
        """Persist cache entry."""

    @abstractmethod
    def cleanup_expired(self) -> None:
        """Remove expired entries."""
