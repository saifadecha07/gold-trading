import pandas as pd
import numpy as np
import json
import os
import re
import sqlite3
import requests
import time
import concurrent.futures
from datetime import datetime, timedelta

import yfinance as yf
from google import genai

# ==========================================
# 0. CONFIG — ENV VARS
# ==========================================
DB_FILE               = os.getenv("DB_PATH", "trade_history.db")
DATABASE_URL          = os.getenv("DATABASE_URL")
_DB_IS_POSTGRES       = bool(DATABASE_URL)

GEMINI_API_KEY        = os.getenv("GEMINI_API_KEY")
FINNHUB_API_KEY       = os.getenv("FINNHUB_API_KEY")
ALPHA_VANTAGE_API_KEY = os.getenv("ALPHA_VANTAGE_API_KEY")

LLM_MAX_RETRIES       = int(os.getenv("LLM_MAX_RETRIES", "3"))

if _DB_IS_POSTGRES:
    import psycopg2
    import psycopg2.extras


# ==========================================
# 1. DATABASE
# ==========================================
def _get_db():
    if _DB_IS_POSTGRES:
        conn = psycopg2.connect(DATABASE_URL)
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id                SERIAL PRIMARY KEY,
                    timestamp         TEXT,
                    action            TEXT,
                    stop_loss_price   REAL,
                    take_profit_price REAL,
                    confidence_score  REAL,
                    reasoning         TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS news_cache (
                    key     TEXT PRIMARY KEY,
                    data    TEXT,
                    expires TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id             SERIAL PRIMARY KEY,
                    timestamp      TEXT,
                    type           TEXT,
                    gold_weight    REAL,
                    price_per_unit REAL,
                    note           TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS portfolio_config (
                    id           INTEGER PRIMARY KEY,
                    cash_balance REAL DEFAULT 0
                )
            """)
            cur.execute(
                "INSERT INTO portfolio_config (id, cash_balance) VALUES (1, 1500)"
                " ON CONFLICT (id) DO NOTHING"
            )
        conn.commit()
        return conn
    else:
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp         TEXT,
                action            TEXT,
                stop_loss_price   REAL,
                take_profit_price REAL,
                confidence_score  REAL,
                reasoning         TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS news_cache (
                key     TEXT PRIMARY KEY,
                data    TEXT,
                expires TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp      TEXT,
                type           TEXT,
                gold_weight    REAL,
                price_per_unit REAL,
                note           TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS portfolio_config (
                id           INTEGER PRIMARY KEY,
                cash_balance REAL DEFAULT 0
            )
        """)
        conn.execute(
            "INSERT OR IGNORE INTO portfolio_config (id, cash_balance) VALUES (1, 1500)"
        )
        conn.commit()
        return conn


# ==========================================
# 2. PRICE & MACRO DATA (yfinance)
# ==========================================
def _yf_history(symbol: str, period: str, interval: str, timeout: int = 30) -> pd.DataFrame:
    """yfinance.history() พร้อม timeout — ป้องกัน hang ไม่มีวันจบ"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        future = ex.submit(yf.Ticker(symbol).history, period=period, interval=interval)
        return future.result(timeout=timeout)


def fetch_gold_data(period="60d", interval="1d"):
    """ดึงราคาทอง Gold Futures (GC=F) ย้อนหลัง 60 วัน"""
    df = _yf_history("GC=F", period=period, interval=interval)
    df = df[['Open', 'High', 'Low', 'Close', 'Volume']].dropna()
    if df.empty:
        raise ValueError("Cannot fetch gold price data from yfinance.")
    return df


def fetch_macro_data():
    """ดึง DXY, VIX, US 10Y Yield, USD/THB จาก yfinance"""
    symbols = {
        'DXY':          'DX-Y.NYB',
        'VIX':          '^VIX',
        'US_10Y_Yield': '^TNX',
        'USD_THB':      'USDTHB=X',
    }
    macro = {}
    for key, symbol in symbols.items():
        try:
            hist = _yf_history(symbol, period="5d", interval="1d")
            if not hist.empty:
                current = hist['Close'].iloc[-1]
                prev    = hist['Close'].iloc[-2] if len(hist) >= 2 else current
                macro[key] = round(float(current), 4)
                if key == 'DXY':
                    macro['ROC_DXY'] = round(((current - prev) / prev) * 100, 4)
                if key == 'USD_THB':
                    macro['ROC_USD_THB'] = round(((current - prev) / prev) * 100, 4)
            else:
                macro[key] = 'N/A'
        except Exception as e:
            macro[key] = 'N/A'
            print(f"[WARN] Cannot fetch {key}: {e}")
    return macro


# ==========================================
# 3. NEWS FETCHING (3 Sources) — with cache
# ==========================================
_news_cache: dict = {}


def _db_save_news(key: str, data: list, expires: datetime):
    conn = None
    try:
        conn = _get_db()
        ph  = "%s" if _DB_IS_POSTGRES else "?"
        sql = (
            f"INSERT INTO news_cache (key, data, expires) VALUES ({ph},{ph},{ph})"
            f" ON CONFLICT (key) DO UPDATE SET data=EXCLUDED.data, expires=EXCLUDED.expires"
        ) if _DB_IS_POSTGRES else (
            f"INSERT OR REPLACE INTO news_cache (key, data, expires) VALUES ({ph},{ph},{ph})"
        )
        params = (key, json.dumps(data, ensure_ascii=False), expires.isoformat())
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)
        conn.commit()
    except Exception as e:
        print(f"[WARN] news_cache save error: {e}")
    finally:
        if conn:
            conn.close()


def _db_load_news(key: str):
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT data, expires FROM news_cache WHERE key=%s", (key,))
                row = cur.fetchone()
        else:
            row = conn.execute(
                "SELECT data, expires FROM news_cache WHERE key=?", (key,)
            ).fetchone()
        if row:
            return json.loads(row["data"]), datetime.fromisoformat(row["expires"])
    except Exception as e:
        print(f"[WARN] news_cache load error: {e}")
    finally:
        if conn:
            conn.close()
    return None, None


def _cached(key: str, ttl_minutes: int, fetch_fn):
    # 1. in-memory
    entry = _news_cache.get(key)
    if entry and datetime.now() < entry["expires"]:
        print(f"[CACHE] {key} — memory hit")
        return entry["data"]

    # 2. DB (survives restarts)
    db_data, db_expires = _db_load_news(key)
    if db_data is not None and datetime.now() < db_expires:
        print(f"[CACHE] {key} — DB hit (expires {db_expires.strftime('%H:%M')})")
        _news_cache[key] = {"data": db_data, "expires": db_expires}
        return db_data

    # 3. fetch fresh
    try:
        data = fetch_fn()
        if data:
            expires = datetime.now() + timedelta(minutes=ttl_minutes)
            _news_cache[key] = {"data": data, "expires": expires}
            _db_save_news(key, data, expires)
            return data
    except Exception as e:
        print(f"[WARN] fetch error for {key}: {e}")

    # fallback: stale DB data
    if db_data is not None:
        print(f"[CACHE] {key} — stale fallback")
        return db_data
    return []


def get_yahoo_gold_news(limit=3):
    try:
        news_list = yf.Ticker("GC=F").news
        if not news_list:
            return []
        results = []
        for item in news_list[:limit]:
            content = item.get('content', {})
            results.append({
                'source':    content.get('provider', {}).get('displayName', 'Yahoo Finance'),
                'title':     content.get('title', 'No Title'),
                'url':       content.get('canonicalUrl', {}).get('url', ''),
                'date':      content.get('pubDate', '')[:10],
                'sentiment': None,
            })
        return results
    except Exception as e:
        print(f"[WARN] Yahoo news error: {e}")
        return []


def get_finnhub_market_news(limit=3):
    try:
        url  = f"https://finnhub.io/api/v1/news?category=general&token={FINNHUB_API_KEY}"
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            print(f"[WARN] Finnhub: {resp.status_code}")
            return []
        results = []
        for item in resp.json()[:limit]:
            results.append({
                'source':    item.get('source', 'Finnhub'),
                'title':     item.get('headline', 'No Title'),
                'url':       item.get('url', ''),
                'date':      str(item.get('datetime', ''))[:10],
                'sentiment': None,
            })
        return results
    except Exception as e:
        print(f"[WARN] Finnhub error: {e}")
        return []


def get_alphavantage_gold_news(limit=3):
    try:
        url  = (
            f"https://www.alphavantage.co/query"
            f"?function=NEWS_SENTIMENT&tickers=GLD&limit={limit}"
            f"&apikey={ALPHA_VANTAGE_API_KEY}"
        )
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            return []
        data = resp.json()
        if "Information" in data or "Error Message" in data:
            print(f"[WARN] Alpha Vantage: {data.get('Information') or data.get('Error Message')}")
            return []
        results = []
        for item in data.get('feed', [])[:limit]:
            results.append({
                'source':    item.get('source', 'Alpha Vantage'),
                'title':     item.get('title', 'No Title'),
                'url':       item.get('url', ''),
                'date':      item.get('time_published', '')[:8],
                'sentiment': item.get('overall_sentiment_label', 'Neutral'),
            })
        return results
    except Exception as e:
        print(f"[WARN] Alpha Vantage error: {e}")
        return []


def fetch_all_news(limit_each=3):
    def fmt(items):
        if not items:
            return "No update"
        lines = []
        for n in items:
            tag = f" [Sentiment: {n['sentiment']}]" if n['sentiment'] else ""
            lines.append(f"[{n['date']}] {n['title']}{tag} — {n['url']}")
        return " | ".join(lines)

    return {
        'Macro_Geopolitics': fmt(_cached("finnhub",      60, lambda: get_finnhub_market_news(limit=limit_each))),
        'WGC_Demand_Supply':  fmt(_cached("yahoo",        30, lambda: get_yahoo_gold_news(limit=limit_each))),
        'Trading_Econ_Stats': fmt(_cached("alphavantage", 80, lambda: get_alphavantage_gold_news(limit=limit_each))),
    }


# ==========================================
# 4. MATH ENGINE — Technical Indicators
# ==========================================
def calculate_indicators(df):
    df = df.copy()

    # RSI (14)
    delta = df['Close'].diff()
    gain  = delta.where(delta > 0, 0).ewm(alpha=1/14, adjust=False).mean()
    loss  = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    df['RSI'] = 100 - (100 / (1 + gain / loss))

    # EMA Crossover (14 vs 30)
    df['EMA_14']    = df['Close'].ewm(span=14, adjust=False).mean()
    df['EMA_30']    = df['Close'].ewm(span=30, adjust=False).mean()
    df['MA_Signal'] = np.where(df['EMA_14'] > df['EMA_30'], 1, -1)

    # MACD (12, 26, 9)
    ema_12 = df['Close'].ewm(span=12, adjust=False).mean()
    ema_26 = df['Close'].ewm(span=26, adjust=False).mean()
    df['MACD_Line']      = ema_12 - ema_26
    df['MACD_Signal']    = df['MACD_Line'].ewm(span=9, adjust=False).mean()
    df['MACD_Histogram'] = df['MACD_Line'] - df['MACD_Signal']

    # Bollinger Bands (20)
    df['BB_Mid']   = df['Close'].rolling(window=20).mean()
    std            = df['Close'].rolling(window=20).std()
    df['BB_Upper'] = df['BB_Mid'] + (std * 2)
    df['BB_Lower'] = df['BB_Mid'] - (std * 2)

    # ATR (14)
    hl  = df['High'] - df['Low']
    hc  = (df['High'] - df['Close'].shift()).abs()
    lc  = (df['Low']  - df['Close'].shift()).abs()
    df['ATR_14'] = pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(14).mean()

    # Fibonacci (50-period swing)
    hi   = df['High'].rolling(50).max()
    lo   = df['Low'].rolling(50).min()
    diff = hi - lo
    df['Fibo_50']   = hi - diff * 0.50
    df['Fibo_61_8'] = hi - diff * 0.618

    # Spread
    df['Spread']     = df['High'] - df['Low']
    df['Avg_Spread'] = df['Spread'].rolling(14).mean()

    # ROC (14)
    df['ROC_14'] = df['Close'].pct_change(periods=14) * 100

    return df


# ==========================================
# 5. STATE GENERATORS — Prompt Sections
# ==========================================
def generate_tech_state(row):
    spread_label = "Wide — Caution" if row['Spread'] > row['Avg_Spread'] * 1.5 else "Normal"
    return f"""
# 1. TECHNICAL STATE (D1)
| Indicator | Value | Signal |
|---|---|---|
| Price | {row['Close']:.2f} USD | Current market price |
| RSI (14) | {row['RSI']:.2f} | <30 Oversold / >70 Overbought |
| MA Crossover | {'Golden Cross — Bullish' if row['MA_Signal'] == 1 else 'Death Cross — Bearish'} | EMA14 vs EMA30 |
| EMA 14 / 30 | {row['EMA_14']:.2f} / {row['EMA_30']:.2f} | Short vs medium trend |
| MACD Histogram | {row['MACD_Histogram']:.4f} | >0 Bullish momentum |
| Bollinger Bands | Upper {row['BB_Upper']:.2f} / Lower {row['BB_Lower']:.2f} | Volatility range |
| ATR (14) | {row['ATR_14']:.2f} | Suggested SL distance: {row['ATR_14']*1.5:.2f} |
| Fibonacci | 50%: {row['Fibo_50']:.2f} / 61.8%: {row['Fibo_61_8']:.2f} | Key support/resistance |
| Spread | {row['Spread']:.2f} vs avg {row['Avg_Spread']:.2f} | {spread_label} |
""".strip()


def _tf_row_summary(label: str, row) -> str:
    """สรุป indicator 1 แถวต่อ timeframe สำหรับ multi-TF table"""
    ma = "Golden X" if float(row['MA_Signal']) == 1 else "Death X"
    macd_dir = "▲" if float(row['MACD_Histogram']) > 0 else "▼"
    bb_pos = "Upper" if float(row['Close']) >= float(row['BB_Upper']) else \
             "Lower" if float(row['Close']) <= float(row['BB_Lower']) else "Mid"
    spread_warn = " ⚠️Wide" if float(row['Spread']) > float(row['Avg_Spread']) * 1.5 else ""
    return (
        f"| {label} | {float(row['Close']):.2f} "
        f"| RSI {float(row['RSI']):.1f} "
        f"| {ma} ({float(row['EMA_14']):.1f}/{float(row['EMA_30']):.1f}) "
        f"| MACD {macd_dir}{abs(float(row['MACD_Histogram'])):.2f} "
        f"| BB {bb_pos} ({float(row['BB_Upper']):.1f}/{float(row['BB_Lower']):.1f}) "
        f"| ATR {float(row['ATR_14']):.2f}{spread_warn} |"
    )


def generate_multi_tf_state() -> str:
    """ดึงข้อมูลและคำนวณ indicator ทั้ง 4 timeframe แล้วรวมเป็น section เดียว"""
    TF_CONFIG = [
        ("D1",  "60d",  "1d"),
        ("4H",  "60d",  "4h"),
        ("1H",  "30d",  "1h"),
        ("30M", "10d",  "30m"),
    ]
    lines = [
        "# 1b. MULTI-TIMEFRAME ANALYSIS",
        "Use these to confirm trend alignment across timeframes before acting.",
        "| TF | Price | RSI | EMA Cross (14/30) | MACD Hist | BB Position | ATR |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, period, interval in TF_CONFIG:
        row = None
        last_err = None
        for attempt in range(3):
            try:
                df  = fetch_gold_data(period=period, interval=interval)
                df  = calculate_indicators(df)
                row = df.iloc[-1]
                break
            except Exception as e:
                last_err = e
                time.sleep(2 ** attempt)
        if row is not None:
            lines.append(_tf_row_summary(label, row))
        else:
            lines.append(f"| {label} | N/A | N/A | N/A | N/A | N/A | N/A | (fetch error: {last_err}) |")
    lines.append("")
    lines.append("**Interpretation guide:**")
    lines.append("- All 4 TF aligned bullish → Strong BUY conviction")
    lines.append("- All 4 TF aligned bearish → Strong SELL conviction")
    lines.append("- D1/4H bullish but 1H/30M bearish → Wait for pullback, do not chase")
    lines.append("- D1/4H bearish but 1H/30M bullish → Counter-trend bounce only, high risk")
    return "\n".join(lines)


def generate_macro_state(macro):
    return f"""
# 2. MACRO & INTERMARKET STATE
| Indicator | Value | Interpretation |
|---|---|---|
| DXY | {macro.get('DXY','N/A')} | Strong DXY = pressure on Gold |
| DXY ROC | {macro.get('ROC_DXY','N/A')} | Positive = DXY rising (Gold-negative) |
| USD/THB | {macro.get('USD_THB','N/A')} | Weak Baht = more expensive Thai Gold |
| US 10Y Yield | {macro.get('US_10Y_Yield','N/A')} | High yield = opportunity cost vs Gold |
| VIX | {macro.get('VIX','N/A')} | High VIX = safe-haven Gold demand |
| ROC USD/THB | {macro.get('ROC_USD_THB','N/A')} | Positive = Baht weakening fast |
""".strip()


def generate_news_state(news):
    return f"""
# 3. MACRO NEWS & SENTIMENT
| Source | Headlines | Interpretation |
|---|---|---|
| Finnhub (Macro) | {news.get('Macro_Geopolitics','No update')} | CPI, NFP, Fed, Geopolitics |
| Yahoo Finance (Gold) | {news.get('WGC_Demand_Supply','No update')} | Gold-specific news |
| Alpha Vantage (Sentiment) | {news.get('Trading_Econ_Stats','No update')} | AI sentiment on GLD |
""".strip()


# ==========================================
# 6. MASTER PROMPT ASSEMBLY
# ==========================================
def create_master_prompt(tech_state, macro_state, news_state, history_state="", portfolio_state="", multi_tf_state=""):
    return f"""
# ROLE
You are an elite quantitative trading analyst specializing in Gold (XAU/USD) via Swing Trading.

# CONSTRAINTS & GOALS
1. Analyze market conditions and give a clear BUY / SELL / HOLD signal.
2. Only signal BUY or SELL when the Signal Score justifies it (score ≥ 3 to act).
3. Base decisions strictly on provided data. Do not invent data.

# SIGNAL SCORING SYSTEM
Calculate a raw score from -6 to +6 by summing the following signals. Positive = Bullish, Negative = Bearish.

**Trend & Momentum**
- EMA14 > EMA30 (Golden Cross)              : +2  |  EMA14 < EMA30 (Death Cross): -2
- MACD Histogram > 0 (bullish momentum)     : +1  |  MACD Histogram < 0        : -1
- RSI 40–60 (neutral, trend-following ok)   : +0
- RSI < 40 (oversold, buy opportunity)      : +1  |  RSI > 60 (approaching OB) : -1
- RSI > 70 (overbought, sell signal)        : -2  |  RSI < 30 (strong oversold) : +2

**Macro & Intermarket**
- USD/THB ROC < 0 (Baht strengthening)      : -1  |  ROC > 0 (Baht weakening)  : +1
- DXY ROC < 0 (DXY falling, Gold-positive)  : +1  |  DXY ROC > 0 (rising)      : -1
- VIX > 20 (fear/safe-haven demand)         : +1  |  VIX < 15 (complacent)      : -1

**News Sentiment**
- Alpha Vantage sentiment Bullish            : +1  |  Bearish                    : -1
- Major macro catalyst (Fed, CPI, NFP, war) — Bullish: +1 | Bearish: -1 | Neutral/None: 0

# DECISION RULES
| Score    | Action |
|----------|--------|
| +5 to +6 | BUY    |
| +3 to +4 | BUY    |
| +1 to +2 | HOLD   |
| -1 to -2 | HOLD   |
| -3 to -4 | SELL   |
| -5 to -6 | SELL   |

**Spread Override**: If Spread > 1.5× Avg_Spread, note high slippage risk in reasoning.
**Fibonacci Override**: Price at Fibonacci resistance (±0.5%) adds -1 to score for BUY. Price at support adds +1 for SELL consideration.
**WINDOW**: Optimal execution 19:00–23:00 Thai Time (London/NY overlap).

{tech_state}

{multi_tf_state}

{macro_state}

{news_state}

{history_state}

{portfolio_state}

# OUTPUT FORMAT
Return ONLY a valid JSON object. No markdown, no extra text.
{{
  "action": "BUY" | "SELL" | "HOLD",
  "stop_loss_price": <number — stop loss in USD based on ATR, always provide a real value>,
  "take_profit_price": <number — take profit in USD based on Fibonacci, always provide a real value>,
  "reasoning": "<step-by-step logic combining indicators, macro, news, and playbook>",
  "confidence_score": <float 0.1-1.0, never 0>
}}
""".strip()


# ==========================================
# 7. VALIDATOR & SHORT-TERM MEMORY
# ==========================================
class LLMValidationError(Exception):
    pass


def _derive_signal_score(row, macro: dict = None) -> int:
    """คำนวณ score จาก indicator + macro เพื่อ cross-check กับ LLM"""
    score = 0

    # Tech indicators
    score += 2 if float(row["EMA_14"]) > float(row["EMA_30"]) else -2
    score += 1 if float(row["MACD_Histogram"]) > 0 else -1
    rsi = float(row["RSI"])
    if rsi > 70:    score -= 2
    elif rsi < 30:  score += 2
    elif rsi > 60:  score -= 1
    elif rsi < 40:  score += 1

    # Macro indicators
    if macro:
        roc_usdthb = macro.get("ROC_USD_THB")
        if isinstance(roc_usdthb, (int, float)):
            score += 1 if roc_usdthb > 0 else -1

        roc_dxy = macro.get("ROC_DXY")
        if isinstance(roc_dxy, (int, float)):
            score += 1 if roc_dxy < 0 else -1

        vix = macro.get("VIX")
        if isinstance(vix, (int, float)):
            if vix > 20:    score += 1
            elif vix < 15:  score -= 1

    return score


def _score_to_action(score: int) -> str:
    if score >= 3:  return "BUY"
    if score <= -3: return "SELL"
    return "HOLD"


def validate_llm_decision(decision: dict, row, current_price: float, macro: dict = None) -> dict:
    errors, warnings = [], []

    # Schema validation
    required = {
        "action":            str,
        "stop_loss_price":   (int, float),
        "take_profit_price": (int, float),
        "confidence_score":  (int, float),
        "reasoning":         str,
    }
    for field, typ in required.items():
        if field not in decision:
            errors.append(f"Missing field: '{field}'")
            continue
        if not isinstance(decision[field], typ):
            try:    decision[field] = float(decision[field])
            except: errors.append(f"'{field}' type error: {decision[field]!r}")
    if errors:
        raise LLMValidationError("Schema: " + ", ".join(errors))

    action = str(decision["action"]).upper()
    decision["action"] = action
    sl   = float(decision["stop_loss_price"])
    tp   = float(decision["take_profit_price"])
    conf = float(decision["confidence_score"])
    atr  = float(row["ATR_14"])

    # Action validity
    if action not in ("BUY", "SELL", "HOLD"):
        errors.append(f"action ต้องเป็น BUY/SELL/HOLD ได้รับ: '{action}'")

    # SL/TP direction
    if action == "BUY":
        if sl >= current_price: errors.append(f"BUY: SL ({sl:.2f}) ต้องต่ำกว่าราคา ({current_price:.2f})")
        if tp <= current_price: errors.append(f"BUY: TP ({tp:.2f}) ต้องสูงกว่าราคา ({current_price:.2f})")
    elif action == "SELL":
        if sl <= current_price: errors.append(f"SELL: SL ({sl:.2f}) ต้องสูงกว่าราคา ({current_price:.2f})")
        if tp >= current_price: errors.append(f"SELL: TP ({tp:.2f}) ต้องต่ำกว่าราคา ({current_price:.2f})")

    # ATR bounds
    if atr > 0 and action != "HOLD":
        sl_d = abs(current_price - sl)
        tp_d = abs(tp - current_price)
        if sl_d < atr * 0.3: errors.append(f"SL ใกล้เกินไป: {sl_d:.2f} < 0.3×ATR ({atr*0.3:.2f})")
        if sl_d > atr * 5:   errors.append(f"SL ไกลเกินไป: {sl_d:.2f} > 5×ATR ({atr*5:.2f})")
        if tp_d > atr * 10:  errors.append(f"TP เกินจริง: {tp_d:.2f} > 10×ATR ({atr*10:.2f})")
        if sl_d > 0 and tp_d < sl_d:
            warnings.append(f"R:R ต่ำกว่า 1:1 ({tp_d/sl_d:.2f}) — TP < SL distance")

    # Confidence range
    if not (0.1 <= conf <= 1.0):
        errors.append(f"confidence_score {conf} ต้องอยู่ใน [0.1, 1.0]")

    # Reasoning length
    if len(str(decision.get("reasoning", "")).strip()) < 20:
        errors.append("reasoning สั้นเกินไป — น่าจะเป็น placeholder")

    # Spread warning
    spread     = float(row.get("Spread", 0) or 0)
    avg_spread = float(row.get("Avg_Spread", 0) or 0)
    if avg_spread > 0 and spread > avg_spread * 1.5 and action != "HOLD":
        warnings.append(f"Wide spread ({spread:.2f} > 1.5×{avg_spread:.2f}) — slippage สูง")

    # Fibonacci resistance/support warning
    fibo_50  = float(row.get("Fibo_50",   0) or 0)
    fibo_618 = float(row.get("Fibo_61_8", 0) or 0)
    if action == "BUY" and fibo_50 > 0:
        if abs(current_price - fibo_50) / fibo_50 < 0.005:
            warnings.append(f"ราคาอยู่ใกล้ Fibonacci 50% resistance ({fibo_50:.2f})")
    if action == "SELL" and fibo_618 > 0:
        if abs(current_price - fibo_618) / fibo_618 < 0.005:
            warnings.append(f"ราคาอยู่ใกล้ Fibonacci 61.8% support ({fibo_618:.2f})")

    # Cross-check with derived score
    derived        = _derive_signal_score(row, macro)
    derived_action = _score_to_action(derived)
    if action != "HOLD" and derived_action != action:
        warnings.append(
            f"Score mismatch: derived={derived:+d} → '{derived_action}' แต่ LLM ส่ง '{action}'"
        )

    if errors:
        raise LLMValidationError(f"Validation ล้มเหลว {len(errors)} ข้อ: " + " | ".join(errors))
    if warnings:
        decision["_warnings"] = warnings
        for w in warnings:
            print(f"[VALIDATOR WARN] {w}")

    print(f"[VALIDATOR] PASSED — action={action}, score={derived:+d}, conf={conf:.0%}, SL={sl:.2f}, TP={tp:.2f}")
    return decision


def fetch_recent_trades(days: int = 3) -> list:
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    conn   = _get_db()
    try:
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT timestamp, action, stop_loss_price, take_profit_price, "
                    "confidence_score, reasoning FROM trades WHERE timestamp >= %s ORDER BY id DESC",
                    (cutoff,)
                )
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(
                "SELECT timestamp, action, stop_loss_price, take_profit_price, "
                "confidence_score, reasoning FROM trades WHERE timestamp >= ? ORDER BY id DESC",
                (cutoff,)
            ).fetchall()]
    except Exception as e:
        print(f"[WARN] fetch_recent_trades: {e}")
        rows = []
    finally:
        conn.close()
    return rows


def generate_history_state(trades: list) -> str:
    if not trades:
        return "# 4. HISTORICAL CONTEXT\nNo recent trades in the last 3 days."
    lines = ["# 4. HISTORICAL CONTEXT (last 3 days — avoid repeating failed reasoning)"]
    lines.append("| # | Timestamp | Action | SL | TP | Conf | Reasoning |")
    lines.append("|---|---|---|---|---|---|---|")
    for i, t in enumerate(trades[:10], 1):
        rsn = str(t.get("reasoning") or "")
        rsn = (rsn[:77] + "...") if len(rsn) > 80 else rsn
        lines.append(
            f"| {i} | {str(t.get('timestamp',''))[:16]} | {t.get('action','?')} "
            f"| {t.get('stop_loss_price') or 0:.2f} | {t.get('take_profit_price') or 0:.2f} "
            f"| {float(t.get('confidence_score') or 0):.0%} | {rsn} |"
        )
    return "\n".join(lines)


# ==========================================
# 8b. PORTFOLIO STATUS
# ==========================================
def fetch_portfolio() -> dict:
    """คำนวณ portfolio ปัจจุบันจาก transactions (Weighted Average Cost)"""
    conn = _get_db()
    try:
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM transactions ORDER BY id ASC")
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM transactions ORDER BY id ASC"
            ).fetchall()]
    except Exception as e:
        print(f"[WARN] fetch_portfolio: {e}")
        rows = []
    finally:
        conn.close()

    total_gold = 0.0
    total_cost = 0.0

    for t in rows:
        weight = float(t['gold_weight'])
        price  = float(t['price_per_unit'])
        if t['type'] == 'BUY':
            total_cost += weight * price
            total_gold += weight
        elif t['type'] == 'SELL' and total_gold > 0:
            avg = total_cost / total_gold
            total_cost -= weight * avg
            total_gold -= weight

    if total_gold < 0:
        total_gold = 0.0
        total_cost = 0.0

    avg_cost = (total_cost / total_gold) if total_gold > 0 else 0.0

    # fetch cash balance
    cash_balance = 0.0
    try:
        conn2 = _get_db()
        if _DB_IS_POSTGRES:
            with conn2.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT cash_balance FROM portfolio_config WHERE id=1")
                row = cur.fetchone()
        else:
            row = conn2.execute(
                "SELECT cash_balance FROM portfolio_config WHERE id=1"
            ).fetchone()
        if row:
            cash_balance = float(row["cash_balance"] or 0)
        conn2.close()
    except Exception:
        pass

    return {
        'total_gold':   round(total_gold, 4),
        'avg_cost':     round(avg_cost, 2),
        'total_cost':   round(total_cost, 2),
        'cash_balance': round(cash_balance, 2),
    }


def save_cash_balance(amount: float):
    conn = _get_db()
    ph   = "%s" if _DB_IS_POSTGRES else "?"
    try:
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO portfolio_config (id, cash_balance) VALUES (1, {ph})"
                    f" ON CONFLICT (id) DO UPDATE SET cash_balance=EXCLUDED.cash_balance",
                    (amount,)
                )
        else:
            conn.execute(
                f"INSERT OR REPLACE INTO portfolio_config (id, cash_balance) VALUES (1, {ph})",
                (amount,)
            )
        conn.commit()
    finally:
        conn.close()


def generate_portfolio_state(portfolio: dict, current_gold_thb: float = None) -> str:
    total_gold   = portfolio.get('total_gold', 0)
    avg_cost     = portfolio.get('avg_cost', 0)
    cash_balance = portfolio.get('cash_balance', 0)

    lines = [
        "# 5. PORTFOLIO STATUS",
        "| Field | Value |",
        "|---|---|",
        f"| เงินสดในพอร์ต | {cash_balance:,.0f} บาท |",
    ]

    if total_gold > 0:
        lines.append(f"| ทองที่ถืออยู่ | {total_gold:.4f} บาทน้ำหนัก |")
        lines.append(f"| ราคาทุนเฉลี่ย | {avg_cost:,.0f} บาท/บาทน้ำหนัก |")
        if current_gold_thb and avg_cost > 0:
            current_value = total_gold * current_gold_thb
            cost_value    = total_gold * avg_cost
            pnl           = current_value - cost_value
            pnl_pct       = (pnl / cost_value) * 100
            lines.append(f"| ราคาปัจจุบัน (Gold Now) | {current_gold_thb:,.0f} บาท/บาทน้ำหนัก |")
            lines.append(f"| กำไร/ขาดทุน | {pnl:+,.0f} บาท ({pnl_pct:+.1f}%) |")
    else:
        lines.append("| ทองที่ถืออยู่ | ไม่มี |")

    if current_gold_thb and current_gold_thb > 0 and cash_balance > 0:
        can_buy = cash_balance / current_gold_thb
        lines.append(f"| สามารถซื้อทองได้สูงสุด | {can_buy:.4f} บาทน้ำหนัก (ถ้าใช้เงินทั้งหมด) |")

    lines.append("")
    lines.append("ใช้ข้อมูล portfolio นี้ประกอบการแนะนำใน reasoning เสมอ: แนะนำว่าควรซื้อกี่บาทน้ำหนัก หรือควรขายเท่าไหร่ โดยพิจารณาจากเงินสดที่มี, position ปัจจุบัน และ P/L")
    return "\n".join(lines)


# ==========================================
# 8. LLM CALL — Gemini (with retry)
# ==========================================
def call_llm(prompt: str) -> dict:
    from google.genai import types
    print(f"[LLM] Prompt size: {len(prompt)} chars / ~{len(prompt)//4} tokens")
    client   = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config=types.GenerateContentConfig(
            http_options=types.HttpOptions(timeout=300000)
        )
    )
    raw = response.text.strip()
    match = re.search(r'```(?:json)?\s*([\s\S]*?)```', raw)
    if match:
        raw = match.group(1).strip()
    return json.loads(raw)


def call_llm_with_retry(prompt: str, row, current_price: float, macro: dict = None) -> dict:
    """ยิง Gemini ทีละตัว — ถ้าล้มเหลวรอ 5 นาทีแล้วค่อยยิงตัวถัดไป สำเร็จเมื่อไหร่หยุดทันที"""
    last_error = None
    for attempt in range(1, LLM_MAX_RETRIES + 1):
        if attempt > 1:
            print(f"[LLM] Waiting 300s before attempt {attempt}...")
            time.sleep(600)
        try:
            print(f"[LLM] Attempt {attempt}/{LLM_MAX_RETRIES}...")
            decision = call_llm(prompt)
            decision = validate_llm_decision(decision, row, current_price, macro)
            print(f"[LLM] Success on attempt {attempt}")
            return decision
        except (LLMValidationError, json.JSONDecodeError, ValueError) as e:
            last_error = e
            print(f"[LLM] Attempt {attempt} failed: {e}")
        except Exception as e:
            last_error = e
            print(f"[LLM] Attempt {attempt} failed: {e}")
    raise RuntimeError(f"LLM ล้มเหลวทุก {LLM_MAX_RETRIES} ครั้ง — error ล่าสุด: {last_error}")


# ==========================================
# 9. TRADE LOGGER
# ==========================================
def load_history():
    conn = _get_db()
    try:
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM trades ORDER BY id DESC")
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM trades ORDER BY id DESC"
            ).fetchall()]
        return {"trades": rows}
    finally:
        conn.close()


def save_trade(decision: dict):
    conn = _get_db()
    ph   = "%s" if _DB_IS_POSTGRES else "?"
    sql  = f"""
        INSERT INTO trades
            (timestamp, action, stop_loss_price, take_profit_price,
             confidence_score, reasoning)
        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})
    """
    params = (
        datetime.now().isoformat(),
        decision.get("action"),
        decision.get("stop_loss_price"),
        decision.get("take_profit_price"),
        decision.get("confidence_score"),
        decision.get("reasoning"),
    )
    try:
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)
        conn.commit()
        print("[LOG] Signal saved")
    finally:
        conn.close()


# ==========================================
# 10. MAIN AGENT RUNNER
# ==========================================
def run_agent() -> dict:
    sep = "=" * 55
    print(f"\n{sep}")
    print(f"  GOLD SIGNAL AGENT — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(sep)

    print("[1/4] Fetching gold price data...")
    df = fetch_gold_data()

    print("[2/4] Fetching macro data...")
    macro = fetch_macro_data()

    print("[3/4] Fetching news (Yahoo / Finnhub / Alpha Vantage)...")
    news = fetch_all_news()

    print("[4/4] Calculating indicators & sending to Gemini...")
    df    = calculate_indicators(df)
    row   = df.iloc[-1]
    price = float(row["Close"])

    portfolio = fetch_portfolio()
    try:
        usd_thb_val = macro.get('USD_THB', 33.0)
        current_gold_thb = round(float(price) * float(usd_thb_val) / 31.1035 * 15.244 * 0.965 / 100) * 100
    except Exception:
        current_gold_thb = None
    portfolio_state = generate_portfolio_state(portfolio, current_gold_thb)

    tech_state    = generate_tech_state(row)
    multi_tf_state = generate_multi_tf_state()
    macro_state   = generate_macro_state(macro)
    news_state    = generate_news_state(news)
    history_state = generate_history_state(fetch_recent_trades(days=3))

    prompt   = create_master_prompt(tech_state, macro_state, news_state, history_state, portfolio_state, multi_tf_state)
    decision = call_llm_with_retry(prompt, row, price, macro)

    print(f"\n{'-'*55}")
    print(f"  Action      : {decision.get('action')}")
    print(f"  Stop Loss   : {decision.get('stop_loss_price')} USD")
    print(f"  Take Profit : {decision.get('take_profit_price')} USD")
    print(f"  Confidence  : {float(decision.get('confidence_score', 0)):.0%}")
    print(f"\n  Reasoning:\n  {decision.get('reasoning')}")
    print(sep)

    save_trade(decision)
    return decision


# ==========================================
# ENTRY POINT
# ==========================================
if __name__ == "__main__":
    run_agent()
