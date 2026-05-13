"""Adapter — Hua Seng Heng gold price API."""
from __future__ import annotations
import time
import requests

from ...domain.value_objects.gold_price import GoldPrice


class HuaSengHengClient:
    _URL = "https://apicheckpricev3.huasengheng.com/api/values/getprice/"

    def fetch(self) -> GoldPrice:
        last_err = None
        for attempt in range(1, 4):
            try:
                resp = requests.get(self._URL, timeout=10)
                resp.raise_for_status()
                data = resp.json()
                items = data if isinstance(data, list) else data.get("result", [])
                if not items:
                    raise ValueError("Hua Seng Heng API returned empty data")
                gold = next(
                    (i for i in items if "96" in str(i.get("GoldCode", i.get("name", "")))),
                    items[0],
                )
                buy = float(str(gold.get("Buy") or gold.get("buy", "0")).replace(",", ""))
                sell = float(str(gold.get("Sell") or gold.get("sell", "0")).replace(",", ""))
                if buy <= 0 or sell <= 0:
                    raise ValueError(f"Invalid price buy={buy} sell={sell}")
                return GoldPrice(
                    buy=buy,
                    sell=sell,
                    diff=float(gold.get("diff", 0)),
                    updated=gold.get("date", ""),
                )
            except Exception as e:
                last_err = e
                if attempt < 3:
                    time.sleep(2 * attempt)
        raise last_err
