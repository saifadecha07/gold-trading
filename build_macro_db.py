"""
build_macro_db.py
-----------------
ดึงข้อมูล macro ย้อนหลัง 30m ตั้งแต่ 1 ม.ค. 2568

แหล่งข้อมูล:
  - USD/THB         : Twelve Data API (30m, แบ่ง chunk 3 เดือน/ครั้ง)
  - DXY, VIX, US10Y : yfinance 1h resample -> 30m

รัน: python build_macro_db.py
"""

import json
import sqlite3
import time
import requests
import yfinance as yf
import pandas as pd
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from zoneinfo import ZoneInfo

DB_PATH    = "macro_history.db"
START_DATE = "2025-01-01"
_TZ_THAI   = ZoneInfo("Asia/Bangkok")
TD_API_KEY = "e8d639f768f043eb8c1e55cbe5265250"
TD_BASE    = "https://api.twelvedata.com/time_series"
TD_SLEEP   = 62   # วินาที รอระหว่าง chunk (free plan 8 credits/min)
CHUNK_MONTHS = 3  # 3 เดือน/chunk ≈ 4,320 rows < 5,000 limit


SCHEMA = {
    "db_file":  "macro_history.db",
    "table":    "macro_history",
    "interval": "30min",
    "range":    f"{START_DATE} -> present",
    "timezone": "Asia/Bangkok",
    "source": {
        "USD_THB":      "Twelve Data API USD/THB 30m (chunked 3mo/call)",
        "ROC_USD_THB":  "computed pct_change(1) from USD_THB",
        "DXY":          "yfinance DX-Y.NYB 1h resampled ffill -> 30m",
        "ROC_DXY":      "computed pct_change(1) from DXY",
        "VIX":          "yfinance ^VIX 1h resampled ffill -> 30m",
        "US_10Y_Yield": "yfinance ^TNX 1h resampled ffill -> 30m",
    },
    "columns": [
        {"name": "id",           "type": "INTEGER", "pk": True,  "nullable": False},
        {"name": "timestamp",    "type": "TEXT",    "nullable": False,
         "format": "YYYY-MM-DD HH:MM:SS", "timezone": "Asia/Bangkok"},
        {"name": "DXY",          "type": "REAL",    "nullable": True,
         "description": "US Dollar Index"},
        {"name": "ROC_DXY",      "type": "REAL",    "nullable": True,
         "description": "DXY % change vs previous 30m bar"},
        {"name": "VIX",          "type": "REAL",    "nullable": True,
         "description": "CBOE Volatility Index"},
        {"name": "US_10Y_Yield", "type": "REAL",    "nullable": True,
         "description": "US 10-Year Treasury Yield (%)"},
        {"name": "USD_THB",      "type": "REAL",    "nullable": True,
         "description": "USD/THB exchange rate"},
        {"name": "ROC_USD_THB",  "type": "REAL",    "nullable": True,
         "description": "USD/THB % change vs previous 30m bar"},
    ],
    "index": "idx_ts ON timestamp",
    "query_helper": "SELECT * FROM macro_history WHERE timestamp <= ? ORDER BY timestamp DESC LIMIT 1",
}


# ─── Twelve Data: USD/THB 30m (chunk 3 เดือน/ครั้ง) ─────────────────────────

def fetch_usdthb_td() -> pd.Series:
    all_rows = []
    start_dt = datetime.strptime(START_DATE, "%Y-%m-%d")
    end_dt   = datetime.now()

    chunk_start = start_dt
    chunk_num   = 1

    while chunk_start < end_dt:
        chunk_end = min(chunk_start + relativedelta(months=CHUNK_MONTHS), end_dt)

        print(f"    chunk {chunk_num}: {chunk_start.strftime('%Y-%m-%d')} -> "
              f"{chunk_end.strftime('%Y-%m-%d')} ...", flush=True)

        params = {
            "symbol":     "USD/THB",
            "interval":   "30min",
            "start_date": chunk_start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_date":   chunk_end.strftime("%Y-%m-%d %H:%M:%S"),
            "outputsize": 5000,
            "order":      "ASC",
            "apikey":     TD_API_KEY,
        }
        resp = requests.get(TD_BASE, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        if data.get("status") == "error":
            raise RuntimeError(f"Twelve Data: {data.get('message')}")

        values = data.get("values", [])
        if values:
            all_rows.extend(values)
            print(f"    got {len(values):,} rows | total: {len(all_rows):,}", flush=True)
        else:
            print(f"    no data for this chunk", flush=True)

        chunk_start = chunk_end
        chunk_num  += 1

        if chunk_start < end_dt:
            print(f"    waiting {TD_SLEEP}s ...", flush=True)
            time.sleep(TD_SLEEP)

    if not all_rows:
        raise RuntimeError("USD/THB: ไม่ได้รับข้อมูลเลย")

    df = pd.DataFrame(all_rows)
    df["datetime"] = pd.to_datetime(df["datetime"])
    df = df.drop_duplicates("datetime").set_index("datetime").sort_index()

    # Twelve Data USD/THB returns timestamps in Bangkok time (not UTC)
    # localize directly as Bangkok — do NOT localize as UTC first
    if df.index.tz is None:
        df.index = df.index.tz_localize(_TZ_THAI)

    print(f"\n    USD/THB: {len(df):,} unique rows | "
          f"{df.index[0].strftime('%Y-%m-%d')} -> {df.index[-1].strftime('%Y-%m-%d')}", flush=True)
    return df["close"].astype(float).rename("USD_THB")


# ─── yfinance: DXY / VIX / US10Y (1h -> 30m) ────────────────────────────────

_YF_SYMBOLS = {
    "DXY":          "DX-Y.NYB",
    "VIX":          "^VIX",
    "US_10Y_Yield": "^TNX",
}

def fetch_yf_1h(key: str, symbol: str) -> pd.Series:
    hist = yf.Ticker(symbol).history(start=START_DATE, interval="1h")
    if hist.empty:
        raise RuntimeError(f"yfinance empty: {symbol}")
    s = hist["Close"].copy()
    if s.index.tz is None:
        s.index = s.index.tz_localize("UTC")
    s.index = s.index.tz_convert(_TZ_THAI)
    s = s.resample("30min").ffill()
    return s.rename(key)


# ─── Build DB ────────────────────────────────────────────────────────────────

def build():
    series = {}

    print("[1/4] Fetching USD/THB 30m from Twelve Data (3-month chunks)...")
    series["USD_THB"] = fetch_usdthb_td()

    print("\n[2/4] Fetching DXY / VIX / US10Y from yfinance (1h -> 30m)...")
    for key, sym in _YF_SYMBOLS.items():
        print(f"    {key} ({sym})...", flush=True)
        try:
            series[key] = fetch_yf_1h(key, sym)
        except Exception as e:
            print(f"    [WARN] {key} failed: {e}")

    print("\n[3/4] Aligning & computing ROC...")
    df = pd.DataFrame(series).sort_index().ffill()

    df["ROC_DXY"]     = (df["DXY"].pct_change(1)     * 100).round(4)
    df["ROC_USD_THB"] = (df["USD_THB"].pct_change(1) * 100).round(4)

    df.index = df.index.strftime("%Y-%m-%d %H:%M:%S")
    df.index.name = "timestamp"
    df = df.reset_index()

    cols = ["timestamp", "DXY", "ROC_DXY", "VIX", "US_10Y_Yield", "USD_THB", "ROC_USD_THB"]
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df = df[cols]

    print("\n  NULL summary:")
    for c in cols[1:]:
        n = int(df[c].isna().sum())
        flag = "OK" if n == 0 else f"WARNING {n:,} NULLs"
        print(f"    {c:15}: {flag}")

    print(f"\n[4/4] Writing {len(df):,} rows -> {DB_PATH}...")
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DROP TABLE IF EXISTS macro_history")
    conn.execute("""
        CREATE TABLE macro_history (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp    TEXT NOT NULL,
            DXY          REAL,
            ROC_DXY      REAL,
            VIX          REAL,
            US_10Y_Yield REAL,
            USD_THB      REAL,
            ROC_USD_THB  REAL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ts ON macro_history (timestamp)")
    df.to_sql("macro_history", conn, if_exists="append", index=False)
    conn.commit()
    conn.close()

    print(f"\nDone -- {len(df):,} rows | "
          f"{df['timestamp'].iloc[0]} -> {df['timestamp'].iloc[-1]}")
    print(df.tail(3).to_string(index=False))

    with open("macro_schema.json", "w", encoding="utf-8") as f:
        json.dump(SCHEMA, f, ensure_ascii=False, indent=2)
    print("\nSchema -> macro_schema.json")


def query(ts: str) -> dict | None:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute(
        "SELECT * FROM macro_history WHERE timestamp <= ? ORDER BY timestamp DESC LIMIT 1",
        (ts,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    cols = ["id", "timestamp", "DXY", "ROC_DXY", "VIX", "US_10Y_Yield", "USD_THB", "ROC_USD_THB"]
    return dict(zip(cols, row))


if __name__ == "__main__":
    build()
