import pandas as pd
import numpy as np
import json
import os
import sqlite3
import requests
from datetime import datetime, timedelta

import yfinance as yf
from google import genai

# ==========================================
# 0. CONFIG — API Keys
# ==========================================
STARTING_CAPITAL      = 1500.0
DB_FILE               = os.getenv("DB_PATH", "trade_history.db")
DATABASE_URL          = os.getenv("DATABASE_URL")
_DB_IS_POSTGRES       = bool(DATABASE_URL)

if _DB_IS_POSTGRES:
    import psycopg2
    import psycopg2.extras


def _get_db():
    if _DB_IS_POSTGRES:
        conn = psycopg2.connect(DATABASE_URL)
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id               SERIAL PRIMARY KEY,
                    timestamp        TEXT,
                    action           TEXT,
                    amount_thb       REAL,
                    stop_loss_price  REAL,
                    take_profit_price REAL,
                    confidence_score REAL,
                    reasoning        TEXT,
                    cash_after       REAL,
                    gold_value_after REAL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS news_cache (
                    key      TEXT PRIMARY KEY,
                    data     TEXT,
                    expires  TEXT
                )
            """)
        conn.commit()
        return conn
    else:
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp        TEXT,
                action           TEXT,
                amount_thb       REAL,
                stop_loss_price  REAL,
                take_profit_price REAL,
                confidence_score REAL,
                reasoning        TEXT,
                cash_after       REAL,
                gold_value_after REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS news_cache (
                key      TEXT PRIMARY KEY,
                data     TEXT,
                expires  TEXT
            )
        """)
        conn.commit()
        return conn
GEMINI_API_KEY        = os.getenv("GEMINI_API_KEY")
FINNHUB_API_KEY       = os.getenv("FINNHUB_API_KEY")
ALPHA_VANTAGE_API_KEY = os.getenv("ALPHA_VANTAGE_API_KEY")


# ==========================================
# 1. PRICE & MACRO DATA (yfinance)
# ==========================================
def fetch_gold_data(period="60d", interval="1d"):
    """ดึงราคาทอง Gold Futures (GC=F) ย้อนหลัง 60 วัน"""
    df = yf.Ticker("GC=F").history(period=period, interval=interval)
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
            hist = yf.Ticker(symbol).history(period="5d", interval="1d")
            if not hist.empty:
                current = hist['Close'].iloc[-1]
                prev    = hist['Close'].iloc[-2] if len(hist) >= 2 else current
                macro[key] = round(current, 4)
                if key == 'USD_THB':
                    macro['ROC_USD_THB'] = round(((current - prev) / prev) * 100, 4)
            else:
                macro[key] = 'N/A'
        except Exception as e:
            macro[key] = 'N/A'
            print(f"[WARN] Cannot fetch {key}: {e}")
    return macro


# ==========================================
# 2. NEWS FETCHING (3 Sources) — with cache
# ==========================================
_news_cache: dict = {}  # in-memory layer { key: {"data": [...], "expires": datetime} }


def _db_save_news(key: str, data: list, expires: datetime):
    try:
        conn = _get_db()
        ph = "%s" if _DB_IS_POSTGRES else "?"
        sql = f"""
            INSERT INTO news_cache (key, data, expires) VALUES ({ph}, {ph}, {ph})
            ON CONFLICT (key) DO UPDATE SET data=EXCLUDED.data, expires=EXCLUDED.expires
        """ if _DB_IS_POSTGRES else f"""
            INSERT OR REPLACE INTO news_cache (key, data, expires) VALUES ({ph}, {ph}, {ph})
        """
        params = (key, json.dumps(data, ensure_ascii=False), expires.isoformat())
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[WARN] news_cache save error: {e}")


def _db_load_news(key: str):
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT data, expires FROM news_cache WHERE key=%s", (key,))
                row = cur.fetchone()
        else:
            row = conn.execute("SELECT data, expires FROM news_cache WHERE key=?", (key,)).fetchone()
        conn.close()
        if row:
            return json.loads(row["data"]), datetime.fromisoformat(row["expires"])
    except Exception as e:
        print(f"[WARN] news_cache load error: {e}")
    return None, None


def _cached(key: str, ttl_minutes: int, fetch_fn):
    # 1. check in-memory
    entry = _news_cache.get(key)
    if entry and datetime.now() < entry["expires"]:
        print(f"[CACHE] {key} — memory cache hit")
        return entry["data"]

    # 2. check DB (survives restarts)
    db_data, db_expires = _db_load_news(key)
    if db_data is not None and datetime.now() < db_expires:
        print(f"[CACHE] {key} — DB cache hit (expires {db_expires.strftime('%H:%M')})")
        _news_cache[key] = {"data": db_data, "expires": db_expires}
        return db_data

    # 3. fetch fresh — fallback to stale DB data if fetch fails
    try:
        data = fetch_fn()
        if data:
            expires = datetime.now() + timedelta(minutes=ttl_minutes)
            _news_cache[key] = {"data": data, "expires": expires}
            _db_save_news(key, data, expires)
            return data
    except Exception as e:
        print(f"[WARN] fetch error for {key}: {e}")

    # fallback: return stale DB data rather than empty
    if db_data is not None:
        print(f"[CACHE] {key} — using stale DB data as fallback")
        return db_data
    return []


def get_yahoo_gold_news(limit=3):
    """ดึงข่าวทองคำจาก Yahoo Finance — ไม่ต้อง API Key"""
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
    """ดึงข่าวเศรษฐกิจมหภาคจาก Finnhub"""
    try:
        url = f"https://finnhub.io/api/v1/news?category=general&token={FINNHUB_API_KEY}"
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            print(f"[WARN] Finnhub error: {resp.status_code}")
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
    """ดึงข่าวทองคำ (GLD) พร้อม AI Sentiment จาก Alpha Vantage"""
    try:
        url = (
            f"https://www.alphavantage.co/query"
            f"?function=NEWS_SENTIMENT&tickers=GLD&limit={limit}"
            f"&apikey={ALPHA_VANTAGE_API_KEY}"
        )
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            print(f"[WARN] Alpha Vantage error: {resp.status_code}")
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
    """รวมข่าวจากทุกแหล่ง → dict พร้อมส่งเข้า prompt"""
    def fmt(items):
        if not items:
            return "No update"
        lines = []
        for n in items:
            tag = f" [Sentiment: {n['sentiment']}]" if n['sentiment'] else ""
            lines.append(f"[{n['date']}] {n['title']}{tag} — {n['url']}")
        return " | ".join(lines)

    return {
        'Macro_Geopolitics': fmt(_cached("finnhub",     60,  lambda: get_finnhub_market_news(limit=limit_each))),
        'WGC_Demand_Supply':  fmt(_cached("yahoo",       30,  lambda: get_yahoo_gold_news(limit=limit_each))),
        'Trading_Econ_Stats': fmt(_cached("alphavantage", 360, lambda: get_alphavantage_gold_news(limit=limit_each))),
    }


# ==========================================
# 3. MATH ENGINE — Technical Indicators
# ==========================================
def calculate_indicators(df):
    df = df.copy()

    # RSI (14)
    delta = df['Close'].diff()
    gain  = delta.where(delta > 0, 0).ewm(alpha=1/14, adjust=False).mean()
    loss  = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    df['RSI'] = 100 - (100 / (1 + gain / loss))

    # EMA Crossover (14 vs 30)
    df['EMA_14']   = df['Close'].ewm(span=14, adjust=False).mean()
    df['EMA_30']   = df['Close'].ewm(span=30, adjust=False).mean()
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

    return df


# ==========================================
# 4. STATE GENERATORS — Prompt Sections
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


def generate_macro_state(macro):
    return f"""
# 2. MACRO & INTERMARKET STATE
| Indicator | Value | Interpretation |
|---|---|---|
| DXY | {macro.get('DXY','N/A')} | Strong DXY = pressure on Gold |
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


def generate_portfolio_state(capital, gold_value_thb):
    total = capital + gold_value_thb
    pnl   = total - STARTING_CAPITAL
    pct   = (pnl / STARTING_CAPITAL) * 100
    return f"""
# 4. PORTFOLIO STATE
- Starting Capital    : {STARTING_CAPITAL:.2f} THB
- Current Cash        : {capital:.2f} THB
- Gold Holdings Value : {gold_value_thb:.2f} THB
- Total Value         : {total:.2f} THB
- Unrealized P&L      : {pnl:+.2f} THB ({pct:+.2f}%)
""".strip()


# ==========================================
# 5. MASTER PROMPT ASSEMBLY
# ==========================================
def create_master_prompt(tech_state, macro_state, news_state):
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
- DXY falling (Gold-positive)               : +1  |  DXY rising (Gold-negative) : -1
- VIX > 20 (fear/safe-haven demand)         : +1  |  VIX < 15 (complacent)      : -1

**News Sentiment**
- Alpha Vantage sentiment Bullish            : +1  |  Bearish                    : -1
- Major macro catalyst (Fed, CPI, NFP, war) — Bullish: +1 | Bearish: -1 | Neutral/None: 0

# DECISION RULES
| Score    | Action | Position Size (% of available cash/gold) |
|----------|--------|------------------------------------------|
| +5 to +6 | BUY    | 80–100%                                  |
| +3 to +4 | BUY    | 40–60%                                   |
| +1 to +2 | HOLD   | No trade — wait for clearer signal       |
| -1 to -2 | HOLD   | No trade — wait for clearer signal       |
| -3 to -4 | SELL   | 40–60% of gold holdings                  |
| -5 to -6 | SELL   | 80–100% of gold holdings                 |

**Spread Override**: If Spread > 1.5× Avg_Spread, reduce position size by half (wide spread = higher slippage risk).
**Fibonacci Override**: Price at Fibonacci resistance (±0.5%) adds -1 to score for BUY. Price at support adds +1 for SELL consideration.
**WINDOW**: Optimal execution 19:00–23:00 Thai Time (London/NY overlap).

{tech_state}

{macro_state}

{news_state}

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
# 6. LLM CALL — Gemini
# ==========================================
def call_llm(prompt: str) -> dict:
    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
    raw = response.text.strip()
    # strip markdown code block if Gemini wraps response in ```json ... ```
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    return json.loads(raw.strip())


# ==========================================
# 7. TRADE LOGGER
# ==========================================
def load_history():
    conn = _get_db()
    if _DB_IS_POSTGRES:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT * FROM trades ORDER BY id DESC")
            rows = [dict(r) for r in cur.fetchall()]
    else:
        rows = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY id DESC").fetchall()]
    conn.close()
    return {"starting_capital": STARTING_CAPITAL, "trades": rows}


def save_trade(decision: dict, capital: float, gold_value_thb: float):
    conn = _get_db()
    ph = "%s" if _DB_IS_POSTGRES else "?"
    sql = f"""
        INSERT INTO trades
            (timestamp, action, amount_thb, stop_loss_price, take_profit_price,
             confidence_score, reasoning, cash_after, gold_value_after)
        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
    """
    params = (
        datetime.now().isoformat(),
        decision.get("action"),
        decision.get("amount_thb"),
        decision.get("stop_loss_price"),
        decision.get("take_profit_price"),
        decision.get("confidence_score"),
        decision.get("reasoning"),
        capital,
        gold_value_thb,
    )
    if _DB_IS_POSTGRES:
        with conn.cursor() as cur:
            cur.execute(sql, params)
    else:
        conn.execute(sql, params)
    conn.commit()
    conn.close()
    print(f"[LOG] Trade saved")


# ==========================================
# 8. MAIN AGENT RUNNER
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
    df  = calculate_indicators(df)
    row = df.iloc[-1]

    tech_state  = generate_tech_state(row)
    macro_state = generate_macro_state(macro)
    news_state  = generate_news_state(news)

    prompt   = create_master_prompt(tech_state, macro_state, news_state)
    decision = call_llm(prompt)

    print(f"\n{'-'*55}")
    print(f"  Action      : {decision.get('action')}")
    print(f"  Stop Loss   : {decision.get('stop_loss_price')} USD")
    print(f"  Take Profit : {decision.get('take_profit_price')} USD")
    print(f"  Confidence  : {float(decision.get('confidence_score', 0)):.0%}")
    print(f"\n  Reasoning:\n  {decision.get('reasoning')}")
    print(sep)

    save_trade(decision, 0, 0)
    return decision


# ==========================================
# ENTRY POINT
# ==========================================
if __name__ == "__main__":
    run_agent()
