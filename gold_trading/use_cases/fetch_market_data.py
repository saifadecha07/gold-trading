"""Use Case — Fetch all market data needed for a signal cycle."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from ..domain.value_objects.technical_indicators import TechnicalIndicators
from ..domain.value_objects.macro_data import MacroData
from ..domain.value_objects.gold_price import GoldPrice


@dataclass
class MarketData:
    gold_price: GoldPrice
    ind_30m: TechnicalIndicators
    ind_5m: TechnicalIndicators
    macro: MacroData


class FetchMarketData:
    def __init__(self, gold_client, indicator_client, macro_client):
        self._gold = gold_client
        self._ind = indicator_client
        self._macro = macro_client

    def execute(self) -> MarketData:
        results = {}
        tasks = {
            "gold":  lambda: self._gold.fetch(),
            "ind30": lambda: self._ind.fetch("30m"),
            "ind5":  lambda: self._ind.fetch("5m"),
            "macro": lambda: self._macro.fetch(),
        }
        with ThreadPoolExecutor(max_workers=4) as ex:
            futures = {ex.submit(fn): key for key, fn in tasks.items()}
            for future in as_completed(futures):
                results[futures[future]] = future.result()

        return MarketData(
            gold_price=results["gold"],
            ind_30m=results["ind30"],
            ind_5m=results["ind5"],
            macro=results["macro"],
        )
