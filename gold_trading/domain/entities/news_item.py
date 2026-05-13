"""NewsItem value object."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class NewsItem:
    source: str
    title: str
    url: str
    date: str
    pub_ts: datetime | None = None
    sentiment: str | None = None  # "BULLISH" | "BEARISH" | "NEUTRAL" — filled by LLM
