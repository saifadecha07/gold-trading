"""Adapter — Twelve Data API (XAU/USD indicators)."""
from __future__ import annotations
import threading
import time
import requests
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed

from ...domain.value_objects.technical_indicators import TechnicalIndicators
from ...config.settings import TWELVE_DATA_API_KEY, TD_MAX_WAIT_SEC


_TD_INTERVAL_MAP = {
    "1d": "1day", "4h": "4h", "1h": "1h",
    "30m": "30min", "15m": "15min", "5m": "5min",
}

_call_times: list = []
_lock = threading.Lock()


def _rate_guard() -> None:
    while True:
        with _lock:
            now_ts = time.time()
            _call_times[:] = [t for t in _call_times if now_ts - t < 60]
            if len(_call_times) < 8:
                _call_times.append(now_ts)
                return
            wait = 60 - (now_ts - _call_times[0]) + 0.2
            if wait > TD_MAX_WAIT_SEC:
                raise RuntimeError(f"Twelve Data rate limit wait {wait:.0f}s > {TD_MAX_WAIT_SEC}s")
        time.sleep(wait)


def _indicator(endpoint: str, interval: str, **params) -> dict:
    last_err = None
    for attempt in range(3):
        _rate_guard()
        p = {"symbol": "XAU/USD", "interval": interval,
             "outputsize": 1, "apikey": TWELVE_DATA_API_KEY, **params}
        resp = requests.get(f"https://api.twelvedata.com/{endpoint}", params=p, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "error":
            msg = data.get("message", "")
            if any(k in msg.lower() for k in ("api key", "invalid key", "unauthorized")):
                raise RuntimeError(f"Twelve Data permanent key error: {msg}")
            last_err = ValueError(f"Twelve Data [{endpoint}]: {msg}")
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
            raise last_err
        values = data.get("values")
        if not values:
            last_err = ValueError(f"Twelve Data [{endpoint}]: empty values")
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
            raise last_err
        return values[0]
    raise last_err


def _ohlcv(interval: str, outputsize: int = 50) -> pd.DataFrame:
    _rate_guard()
    p = {"symbol": "XAU/USD", "interval": interval,
         "outputsize": outputsize, "order": "ASC", "apikey": TWELVE_DATA_API_KEY}
    resp = requests.get("https://api.twelvedata.com/time_series", params=p, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") == "error":
        raise ValueError(f"Twelve Data time_series: {data.get('message')}")
    values = data.get("values", [])
    if not values:
        return pd.DataFrame()
    df = pd.DataFrame(values)
    df.index = pd.to_datetime(df["datetime"])
    df = df.drop(columns=["datetime"])
    for col in df.columns:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df.columns = [c.capitalize() for c in df.columns]
    return df


class TwelveDataClient:
    def fetch(self, interval: str = "30m") -> TechnicalIndicators:
        td_int = _TD_INTERVAL_MAP.get(interval, "30min")
        ind: dict = {}
        df = None

        tasks = {
            "rsi":    lambda: {"RSI": float(_indicator("rsi", td_int, time_period=14)["rsi"])},
            "ema":    self._fetch_ema(td_int),
            "macd":   self._fetch_macd(td_int),
            "bbands": self._fetch_bbands(td_int),
            "atr":    lambda: {"ATR_14": float(_indicator("atr", td_int, time_period=14)["atr"])},
            "roc":    lambda: {"ROC_14": float(_indicator("roc", td_int, time_period=14)["roc"])},
            "ohlcv":  lambda: _ohlcv(td_int, outputsize=60),
        }
        with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
            futures = {ex.submit(fn): key for key, fn in tasks.items()}
            for future in futures:
                result = future.result()
                if isinstance(result, pd.DataFrame):
                    df = result
                else:
                    ind.update(result)

        if df is None or df.empty:
            raise ValueError(f"No OHLCV data for {td_int}")

        ind.update({
            "Close": float(df["Close"].iloc[-1]),
            "Open":  float(df["Open"].iloc[-1]),
            "High":  float(df["High"].iloc[-1]),
            "Low":   float(df["Low"].iloc[-1]),
        })
        hi, lo = float(df["High"].max()), float(df["Low"].min())
        diff = hi - lo
        ind["Fibo_50"]   = round(hi - diff * 0.50, 2)
        ind["Fibo_61_8"] = round(hi - diff * 0.618, 2)
        spreads = df["High"] - df["Low"]
        ind["Spread"]     = float(spreads.iloc[-1])
        ind["Avg_Spread"] = float(spreads.rolling(14).mean().iloc[-1])

        return TechnicalIndicators.from_dict(ind, interval)

    @staticmethod
    def _fetch_ema(td_int):
        def fn():
            v14 = _indicator("ema", td_int, time_period=14)
            v30 = _indicator("ema", td_int, time_period=30)
            e14, e30 = float(v14["ema"]), float(v30["ema"])
            return {"EMA_14": e14, "EMA_30": e30, "MA_Signal": 1 if e14 > e30 else -1}
        return fn

    @staticmethod
    def _fetch_macd(td_int):
        def fn():
            v = _indicator("macd", td_int, fast_period=12, slow_period=26, signal_period=9)
            return {"MACD_Line": float(v["macd"]), "MACD_Signal": float(v["macd_signal"]),
                    "MACD_Histogram": float(v["macd_hist"])}
        return fn

    @staticmethod
    def _fetch_bbands(td_int):
        def fn():
            v = _indicator("bbands", td_int, time_period=20, sd=2)
            return {"BB_Upper": float(v["upper_band"]), "BB_Mid": float(v["middle_band"]),
                    "BB_Lower": float(v["lower_band"])}
        return fn
