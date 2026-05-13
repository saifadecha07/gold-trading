"""Use Case — Fetch news with caching layer."""
from __future__ import annotations
from datetime import timedelta
from threading import Lock
from datetime import datetime

from ..domain.repositories.news_cache_repository import INewsCacheRepository


class FetchNews:
    _mem_cache: dict = {}
    _lock: Lock = Lock()

    def __init__(
        self,
        cache_repo: INewsCacheRepository,
        yahoo_client,
        finnhub_client,
        now_fn=None,
    ):
        self._cache = cache_repo
        self._yahoo = yahoo_client
        self._finnhub = finnhub_client
        self._now = now_fn or datetime.utcnow

    def execute(self, limit_each: int = 3) -> dict:
        return {
            "Yahoo_Gold": self._cached("yahoo", 30, lambda: self._yahoo.fetch(limit_each)),
            "Finnhub_Macro": self._cached("finnhub", 60, lambda: self._finnhub.fetch(limit_each)),
        }

    def _cached(self, key: str, ttl_min: int, fetch_fn) -> str:
        now = self._now()

        with self._lock:
            entry = self._mem_cache.get(key)
            if entry and now < entry["expires"]:
                return self._fmt(entry["data"])

        db_data, db_expires = self._cache.get(key)
        if db_data is not None and now < db_expires:
            with self._lock:
                self._mem_cache[key] = {"data": db_data, "expires": db_expires}
            return self._fmt(db_data)

        try:
            data = fetch_fn()
            if data:
                expires = now + timedelta(minutes=ttl_min)
                with self._lock:
                    self._mem_cache[key] = {"data": data, "expires": expires}
                self._cache.set(key, data, expires)
                return self._fmt(data)
        except Exception as e:
            print(f"[WARN] fetch_news {key}: {e}")

        return self._fmt(db_data) if db_data else "No update"

    @staticmethod
    def _fmt(items: list | None) -> str:
        if not items:
            return "No update"
        return " | ".join(f"[{n['date']}] {n['title']}" for n in items)
