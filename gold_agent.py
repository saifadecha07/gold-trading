import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import json
import os

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8")
import re
import sqlite3
import requests
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo  # Python 3.9+ built-in
from google import genai
import threading

_TZ_THAI = ZoneInfo("Asia/Bangkok")


def now_thai() -> datetime:
    """คืน datetime ปัจจุบันตามเวลาไทย (Asia/Bangkok, UTC+7) แบบ naive เพื่อเก็บใน DB"""
    return datetime.now(_TZ_THAI).replace(tzinfo=None)


# ==========================================
# 0. CONFIG — ENV VARS
# ==========================================
DB_FILE = os.getenv("DB_PATH", "trade_history.db")
DATABASE_URL = os.getenv("DATABASE_URL")
_DB_IS_POSTGRES = bool(DATABASE_URL)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or ""
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY") or ""
# รองรับหลาย account: TWELVE_DATA_API_KEYS=key1,key2,...,key10
# backward compat: ถ้าไม่มี TWELVE_DATA_API_KEYS ใช้ TWELVE_DATA_API_KEY แทน
_TD_KEYS: list[str] = [
    k.strip()
    for k in (os.getenv("TWELVE_DATA_API_KEYS") or os.getenv("TWELVE_DATA_API_KEY") or "").split(",")
    if k.strip()
]
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or ""
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or ""
TRADE_LOG_API_KEY = os.getenv("TRADE_LOG_API_KEY") or ""
TRADE_LOG_BASE_URL = (
    os.getenv("TRADE_LOG_BASE_URL")
    or "https://goldtrade-logs-api.poonnatuch.workers.dev"
).rstrip("/")
TRADE_LOG_TIMEOUT_SEC = max(3, int(os.getenv("TRADE_LOG_TIMEOUT_SEC", "10")))
TRADE_LOG_ENABLED = os.getenv("TRADE_LOG_ENABLED", "true").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)

# ตรวจสอบ API keys ที่จำเป็น — crash เร็วพร้อมข้อความชัดเจน แทนที่จะ fail ลึกใน code
_missing = [
    k
    for k, v in [
        ("GEMINI_API_KEY", GEMINI_API_KEY),
        ("FINNHUB_API_KEY", FINNHUB_API_KEY),
    ]
    if not v
]
if not _TD_KEYS:
    _missing.append("TWELVE_DATA_API_KEYS (หรือ TWELVE_DATA_API_KEY)")
if _missing:
    raise EnvironmentError(
        f"Missing required environment variables: {', '.join(_missing)}"
    )
print(f"[TD] Loaded {len(_TD_KEYS)} Twelve Data key(s)")

# Telegram เป็น optional — แจ้งเตือนตอน startup แทนที่จะ fail เงียบๆ ตอน runtime
if not os.getenv("TELEGRAM_BOT_TOKEN") or not os.getenv("TELEGRAM_CHAT_ID"):
    print(
        "[WARN] TELEGRAM_BOT_TOKEN หรือ TELEGRAM_CHAT_ID ไม่ได้ตั้งค่า — การแจ้งเตือน Telegram จะถูกปิด"
    )

if TRADE_LOG_ENABLED and not TRADE_LOG_API_KEY:
    print(
        "[WARN] TRADE_LOG_API_KEY ไม่ได้ตั้งค่า — ระบบจะบันทึก signal เฉพาะในฐานข้อมูลภายใน ยังไม่ส่งเข้า Trade Log API กลาง"
    )

LLM_MAX_RETRIES = max(1, int(os.getenv("LLM_MAX_RETRIES", "3")))
TD_MAX_WAIT_SEC = int(
    os.getenv("TD_MAX_WAIT_SEC", "120")
)  # max sleep ใน rate guard (ป้องกัน hang)
GEMINI_SENTIMENT_MODEL = os.getenv(
    "GEMINI_SENTIMENT_MODEL", "gemini-2.5-flash"
)  # model สำหรับวิเคราะห์ sentiment ข่าว
GEMINI_TRADING_MODEL = os.getenv(
    "GEMINI_TRADING_MODEL", "gemini-3-flash-preview"
)  # model หลักสำหรับ trading decision
GEMINI_FALLBACK_MODEL = os.getenv(
    "GEMINI_FALLBACK_MODEL", "gemini-2.5-flash"
)  # model สำรอง ใช้เมื่อ model หลักล้มเหลว 2 ครั้ง
GEMINI_THINKING_LEVEL = os.getenv(
    "GEMINI_THINKING_LEVEL", "medium"
)  # low/medium/high — สำหรับ 3.1-pro-preview
GEMINI_FALLBACK_THINKING_LEVEL = os.getenv(
    "GEMINI_FALLBACK_THINKING_LEVEL", "low"
)  # low/minimal — สำหรับ flash fallback

# --- Quota & Session ---
QUOTA_MIN_TRADES = int(
    os.getenv("QUOTA_MIN_TRADES", "2")
)  # จำนวนเทรดขั้นต่ำต่อ session (BUY หรือ SELL แต่ละครั้ง = 1 เทรด)
ALPHA_SCORE_THRESHOLD = int(
    os.getenv("ALPHA_SCORE_THRESHOLD", "4")
)  # Phase 1: Alpha Hunter — ต้องการ confluence ที่แข็งแกร่ง
QUOTA_SCORE_THRESHOLD = int(
    os.getenv("QUOTA_SCORE_THRESHOLD", "3")
)  # Phase 2: Quota Filler
SPREAD_LIMIT_THB = int(
    os.getenv("SPREAD_LIMIT_THB", "125")
)  # spread ฮั่วเซ่งเฮง (บาท) ที่ยอมรับได้
EMERG_BE_MAX_LOSS_THB = int(os.getenv("EMERG_BE_MAX_LOSS_THB", "100"))  # ยอมขาดทุนสูงสุด 100 บาท/บาทน้ำหนักสำหรับ emergency BE
EMERGENCY_MINUTES = int(
    os.getenv("EMERGENCY_MINUTES", "60")
)  # นาทีที่เหลือที่จะ trigger soft emergency (เพิ่มจาก 30 → 60)
HARD_EMERGENCY_MINUTES = int(
    os.getenv("HARD_EMERGENCY_MINUTES", "30")
)  # นาทีที่เหลือที่จะ trigger hard emergency (เพิ่มจาก 15 → 30)
FINAL_EMERGENCY_MINUTES = int(
    os.getenv("FINAL_EMERGENCY_MINUTES", "10")
)  # นาทีสุดท้าย: force + SL/TP แคบมาก ปิดเร็ว (เพิ่มจาก 5 → 10)
EMERGENCY_SCORE_THRESHOLD = int(
    os.getenv("EMERGENCY_SCORE_THRESHOLD", "2")
)  # threshold ลดลงเมื่อ emergency + ขาด quota
EMERGENCY_MIN_SCORE = int(
    os.getenv("EMERGENCY_MIN_SCORE", "2")
)  # soft emergency: force เฉพาะ score ≥ 2 (hard/final bypass ทั้งหมด)
MIN_SL_DISTANCE_THB = int(
    os.getenv("MIN_SL_DISTANCE_THB", "150")
)  # ระยะขั้นต่ำของ SL จากราคาซื้อ (บาท) — spread แค่ 100 THB จึงลดได้
MIN_TP_DISTANCE_THB = int(
    os.getenv("MIN_TP_DISTANCE_THB", "150")
)  # ระยะขั้นต่ำของ TP จากราคาซื้อ (บาท) — spread ~100 THB → floor 150 = กำไร net 1 บาท
EMERGENCY_SL_THB = int(
    os.getenv("EMERGENCY_SL_THB", "150")
)  # SL สำหรับ soft/hard emergency — ตัดขาดทุนเร็ว ≈ -2 บาท/ไม้
EMERGENCY_TP_THB = int(
    os.getenv("EMERGENCY_TP_THB", "200")
)  # TP สำหรับ soft/hard emergency — backup กรณี breakeven check cooldown ≈ +2.8 บาท/ไม้
FINAL_SL_THB = int(
    os.getenv("FINAL_SL_THB", "100")
)  # SL สำหรับ final emergency (10 นาทีสุดท้าย) — ตัดเร็วกว่า
FINAL_TP_THB = int(
    os.getenv("FINAL_TP_THB", "100")
)  # TP สำหรับ final emergency — backup กรณี breakeven check cooldown
TIME_EXIT_MINUTES = int(
    os.getenv("TIME_EXIT_MINUTES", "150")
)  # นาทีพื้นฐานที่ถือแล้วควรพิจารณาออก
TIME_EXIT_EXTEND_MIN = int(
    os.getenv("TIME_EXIT_EXTEND_MIN", "180")
)  # ยืดเวลาได้สูงสุด (ถ้าขาดทุนน้อย < 40% ของ SL)
TIME_EXIT_LOSS_PCT = float(
    os.getenv("TIME_EXIT_LOSS_PCT", "40")
)  # ถ้าขาดทุน ≥ N% ของ SL distance → ออกที่ TIME_EXIT_MINUTES

# PRE-CLOSE (Item 1): sessions ที่ตามด้วย gap ยาว — ถ้าขาดทุนให้ force-sell ก่อนปิด
PRE_CLOSE_MINUTES = int(
    os.getenv("PRE_CLOSE_MINUTES", "10")
)  # นาทีก่อนปิดที่จะ trigger pre-close
_GAP_SESSIONS = {"US", "Saturday", "Sunday"}  # sessions ที่ตามด้วย gap ≥ 4h

# RANGING threshold (Item 2): ตลาด sideways ต้องการ score สูงกว่าปกติ
RANGING_SCORE_THRESHOLD = int(os.getenv("RANGING_SCORE_THRESHOLD", "3"))

# NEWS BLACKOUT (Item 5): ไม่เทรด N นาทีก่อนข่าวสำคัญ
NEWS_BLACKOUT_MINUTES = int(os.getenv("NEWS_BLACKOUT_MINUTES", "5"))

# CONSECUTIVE LOSS (Item 6): หลัง SL ติดกัน N ครั้งใน session เดียวกัน → ขึ้น threshold
CONSEC_SL_TRIGGER = int(os.getenv("CONSEC_SL_TRIGGER", "2"))  # จำนวน SL ติดกันที่ trigger
CONSEC_SL_THRESHOLD = int(
    os.getenv("CONSEC_SL_THRESHOLD", "5")
)  # score threshold ใหม่หลัง trigger

# SL ROUND NUMBER (Item 9): ถ้า SL ห่างจากเลขกลม ≤ N → ขยับออก M บาท
SL_ROUND_BUFFER_THB = int(os.getenv("SL_ROUND_BUFFER_THB", "20"))  # ระยะ threshold
SL_ROUND_SHIFT_THB = int(os.getenv("SL_ROUND_SHIFT_THB", "30"))  # ขยับออกกี่บาท
TRAILING_STOP_PCT = float(
    os.getenv("TRAILING_STOP_PCT", "0.5")
)  # ขยับ SL มา breakeven เมื่อกำไรถึง 50% ของ TP distance
SL_COOLDOWN_MINUTES = int(
    os.getenv("SL_COOLDOWN_MINUTES", "60")
)  # cooldown หลัง SL โดน — ห้าม BUY ใหม่ N นาที
RISK_PER_TRADE_PCT = float(
    os.getenv("RISK_PER_TRADE_PCT", "3.0")
)  # % ของเงินที่ยอมเสียต่อ trade (ATR-based sizing)

# FAST CHECK — pre-filter 5 นาที ใช้ cached indicators (ไม่เรียก Twelve Data ซ้ำ)
FAST_CHECK_SCORE_THRESHOLD = float(os.getenv("FAST_CHECK_SCORE_THRESHOLD", "3.0"))  # fast_score ขั้นต่ำก่อน trigger full agent
FAST_CHECK_COOLDOWN_MIN = int(os.getenv("FAST_CHECK_COOLDOWN_MIN", "45"))  # cooldown หลัง trigger (นาที)
IND_CACHE_TTL_MIN = int(os.getenv("IND_CACHE_TTL_MIN", "31"))  # cache หมดอายุหลัง 31 นาที (30m candle + 1 min buffer)
PRICE_MOVE_FORCE_REFRESH_PCT = float(os.getenv("PRICE_MOVE_FORCE_REFRESH_PCT", "0.5"))  # % ราคาเคลื่อน vs cached → force refresh cache


if _DB_IS_POSTGRES:
    import psycopg2
    import psycopg2.extras


# ข้อมูลล่าสุดที่ run_agent() ดึงมา — app.py อ่านจากตรงนี้แทนการเรียก API ซ้ำ
# ใช้ Lock ป้องกัน partial-read ระหว่าง scheduler thread และ HTTP request thread
_last_run_data: dict = {}
_last_run_data_lock = threading.Lock()
_agent_lock = threading.Lock()  # ป้องกัน run_agent() วิ่งพร้อมกันจาก scheduler + check_tp_sl_alert

# Indicator cache — fast_check() อ่านจากตรงนี้แทนการยิง Twelve Data ซ้ำทุก 5 นาที
_ind_cache: dict = {"row": None, "macro": None, "news": None, "gold_thb": None, "fetched_at": None}
_ind_cache_lock = threading.Lock()

# fast_check() cooldown state
_fast_check_state: dict = {"cooldown_until": None, "last_trigger_score": None}
_fast_check_lock = threading.Lock()

# full_check() cooldown state (B-02)
_full_check_cooldown_until: datetime = None
_full_check_lock = threading.Lock()


# ==========================================
# 1. DATABASE
# ==========================================
def _init_db():
    """สร้างตารางและ initial data — เรียกครั้งเดียวตอน startup"""
    if _DB_IS_POSTGRES:
        conn = psycopg2.connect(DATABASE_URL)
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id                SERIAL PRIMARY KEY,
                    timestamp         TEXT,
                    action            TEXT,
                    trade_amount_thb  REAL DEFAULT 0,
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
        conn.close()
    else:
        conn = sqlite3.connect(DB_FILE)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp         TEXT,
                action            TEXT,
                trade_amount_thb  REAL DEFAULT 0,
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
        conn.close()


def _get_db():
    """เปิด connection เท่านั้น — retry 3 ครั้งถ้า Railway DB restart กะทันหัน"""
    if _DB_IS_POSTGRES:
        last_err = None
        for attempt in range(3):
            try:
                return psycopg2.connect(DATABASE_URL)
            except Exception as e:
                last_err = e
                if attempt < 2:
                    wait = 2**attempt  # 1s, 2s
                    print(
                        f"[WARN] DB connect failed (attempt {attempt + 1}/3), retry in {wait}s: {e}"
                    )
                    time.sleep(wait)
        raise last_err
    else:
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row
        return conn


def _migrate_usd_sltp_to_thb():
    """one-time migration: แปลง SL/TP BUY เก่าหน่วย USD → THB (รันที่ startup, idempotent)"""
    USDTHB_FALLBACK = 35.0
    OZ_TO_BAHT = 2.04
    conv = USDTHB_FALLBACK / OZ_TO_BAHT  # ≈ 17.16
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, stop_loss_price, take_profit_price FROM trades"
                    " WHERE action='BUY' AND stop_loss_price > 0 AND stop_loss_price < 10000"
                )
                rows = cur.fetchall()
                for r in rows:
                    new_sl = round(float(r["stop_loss_price"]) * conv, 2)
                    new_tp = round(float(r["take_profit_price"]) * conv, 2)
                    cur.execute(
                        "UPDATE trades SET stop_loss_price=%s, take_profit_price=%s WHERE id=%s",
                        (new_sl, new_tp, r["id"]),
                    )
        else:
            rows = conn.execute(
                "SELECT id, stop_loss_price, take_profit_price FROM trades"
                " WHERE action='BUY' AND stop_loss_price > 0 AND stop_loss_price < 10000"
            ).fetchall()
            for r in rows:
                new_sl = round(float(r["stop_loss_price"]) * conv, 2)
                new_tp = round(float(r["take_profit_price"]) * conv, 2)
                conn.execute(
                    "UPDATE trades SET stop_loss_price=?, take_profit_price=? WHERE id=?",
                    (new_sl, new_tp, r["id"]),
                )
        conn.commit()
        if rows:
            print(f"[MIGRATION] Converted {len(rows)} USD SL/TP entries → THB (×{conv:.2f})")
    except Exception as e:
        print(f"[MIGRATION] _migrate_usd_sltp_to_thb failed: {e}")
    finally:
        if conn:
            conn.close()


_init_db_last_err = None
for _init_attempt in range(5):
    try:
        _init_db()
        break
    except Exception as _init_exc:
        _init_db_last_err = _init_exc
        print(f"[INIT DB] attempt {_init_attempt + 1}/5 failed: {_init_exc} — retry in {2 ** _init_attempt}s")
        time.sleep(2 ** _init_attempt)
else:
    raise RuntimeError(f"DB initialization failed after 5 attempts: {_init_db_last_err}")

_migrate_usd_sltp_to_thb()


# ==========================================
# 2. PRICE & MACRO DATA
# ==========================================

# แปลง interval format → Twelve Data format
_TD_INTERVAL_MAP = {
    "1d": "1day",
    "4h": "4h",
    "1h": "1h",
    "30m": "30min",
    "15m": "15min",
    "5m": "5min",
}


# --- 2A. ราคาทองปัจจุบัน (ฮั่วเซ่งเฮง 96.5%) ---


def fetch_current_gold_price() -> dict:  ### Checked
    """
    ดึงราคาทอง 96.5% (บาททอง) ปัจจุบันจาก API ฮั่วเซ่งเฮง
    ใช้ราคานี้แสดงผลและคำนวณมูลค่า portfolio ในสกุลบาท
    คืน dict: { buy, sell, diff, updated }
    Retry สูงสุด 3 ครั้ง ด้วย exponential backoff (2s, 4s)
    """
    last_err = None
    for attempt in range(1, 4):
        try:
            resp = requests.get(
                "https://apicheckpricev3.huasengheng.com/api/values/getprice/",
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            items = data if isinstance(data, list) else data.get("result", [])
            if not items:
                raise ValueError("Hua Seng Heng API returned empty data")
            # เลือกเฉพาะทอง 96.5% ซึ่งเป็นราคาอ้างอิงของตลาดทองไทย
            gold = next(
                (i for i in items if "96" in str(i.get("GoldCode", i.get("name", "")))),
                items[0],
            )
            buy = gold.get("Buy") or gold.get("buy")
            sell = gold.get("Sell") or gold.get("sell")
            if buy is None or sell is None:
                raise ValueError(
                    f"Hua Seng Heng API: missing buy/sell fields in response: {gold}"
                )
            buy_f, sell_f = (
                float(str(buy).replace(",", "")),
                float(str(sell).replace(",", "")),
            )
            if buy_f <= 0 or sell_f <= 0:
                raise ValueError(
                    f"Hua Seng Heng API: invalid price buy={buy_f} sell={sell_f}"
                )
            return {
                "buy": buy_f,
                "sell": sell_f,
                "diff": float(gold.get("diff", 0)),
                "updated": gold.get("date", ""),
            }
        except Exception as e:
            last_err = e
            if attempt < 3:
                wait = 2 * attempt
                print(
                    f"[WARN] Hua Seng Heng attempt {attempt} failed: {e} — retry in {wait}s"
                )
                time.sleep(wait)
    raise last_err


# --- 2B. Twelve Data helpers (XAU/USD Gold Spot) ---

# Rate limiter แบบ multi-key: แต่ละ key มี call_times แยกกัน (8 calls/min/key)
_td_call_times: dict = {k: [] for k in _TD_KEYS}
_td_key_index: int = 0
_td_lock = threading.Lock()


def _td_get_key() -> str:
    """
    คืน Twelve Data API key ที่มี quota ว่าง (< 8 calls/min)
    วนรอบผ่าน _TD_KEYS ทีละตัว — ถ้าทุก key เต็มให้รอ key ที่จะว่างเร็วที่สุด
    ทำงานแบบ atomic ภายใน lock ป้องกัน race condition ใน parallel threads
    """
    global _td_key_index
    while True:
        with _td_lock:
            now_ts = time.time()
            for _ in range(len(_TD_KEYS)):
                idx = _td_key_index % len(_TD_KEYS)
                key = _TD_KEYS[idx]
                times = _td_call_times[key]
                times[:] = [t for t in times if now_ts - t < 60]
                if len(times) < 8:
                    times.append(now_ts)
                    return key
                _td_key_index += 1  # key นี้เต็ม → ลอง key ถัดไป
            # ทุก key เต็ม → รอ key ที่จะว่างเร็วที่สุด
            earliest = min(
                _td_call_times[k][0] for k in _TD_KEYS if _td_call_times[k]
            )
            wait = max(0.2, 60 - (now_ts - earliest) + 0.2)
            if wait > TD_MAX_WAIT_SEC:
                raise RuntimeError(
                    f"[RATE LIMIT] Twelve Data ทุก {len(_TD_KEYS)} keys เต็ม "
                    f"wait {wait:.0f}s > TD_MAX_WAIT_SEC={TD_MAX_WAIT_SEC}s — quota หมดหรือ API down"
                )
            print(f"[RATE LIMIT] Twelve Data ทุก {len(_TD_KEYS)} key(s) เต็ม — waiting {wait:.1f}s ...")
        time.sleep(wait)


def _td_indicator(endpoint: str, interval: str, **params) -> dict:  ### Checked
    """
    เรียก Twelve Data indicator endpoint คืนค่าล่าสุด 1 จุด (values[0])
    Twelve Data คำนวณทุก indicator ฝั่ง server โดยใช้ข้อมูลย้อนหลังในฐานข้อมูลของเขา
    ไม่จำเป็นต้องดึงข้อมูลราคามาคำนวณเองในโปรแกรม
    - endpoint : เช่น "rsi", "ema", "macd", "bbands", "atr", "roc"
    - interval : Twelve Data format เช่น "1day", "4h", "1h", "30min"
    Retry สูงสุด 3 ครั้ง (backoff 2s, 4s) สำหรับ transient error
    """
    _TD_RETRIES = 3
    last_err: Exception = None
    for attempt in range(_TD_RETRIES):
        p = {
            "symbol": "XAU/USD",
            "interval": interval,
            "outputsize": 1,
            "apikey": _td_get_key(),
            **params,
        }
        resp = requests.get(
            f"https://api.twelvedata.com/{endpoint}", params=p, timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "error":
            msg = data.get("message", "")
            if any(
                k in msg.lower()
                for k in (
                    "api key",
                    "invalid key",
                    "unauthorized",
                    "forbidden",
                    "access denied",
                )
            ):
                raise RuntimeError(f"Twelve Data API key error (permanent): {msg}")
            last_err = ValueError(f"Twelve Data [{endpoint}]: {msg}")
            if attempt < _TD_RETRIES - 1:
                wait = 2 ** (attempt + 1)
                print(
                    f"[RETRY {attempt + 1}/{_TD_RETRIES}] Twelve Data [{endpoint}] error — retry in {wait}s: {msg}"
                )
                time.sleep(wait)
                continue
            raise last_err
        values = data.get("values")
        if not values:
            last_err = ValueError(f"Twelve Data [{endpoint}]: empty values in response")
            if attempt < _TD_RETRIES - 1:
                wait = 2 ** (attempt + 1)
                print(
                    f"[RETRY {attempt + 1}/{_TD_RETRIES}] Twelve Data [{endpoint}] empty — retry in {wait}s"
                )
                time.sleep(wait)
                continue
            raise last_err
        return values[0]
    raise last_err


def _td_ohlcv(interval: str, outputsize: int = 50) -> pd.DataFrame:  ### Checked
    """
    ดึง OHLCV ย้อนหลัง N candles จาก Twelve Data
    ใช้เฉพาะสำหรับคำนวณ Fibonacci (50-period swing) และ Spread
    เนื่องจาก Twelve Data ไม่มี endpoint สำหรับทั้งสองตัวนี้
    """
    _TD_RETRIES = 3
    last_err: Exception = None
    for attempt in range(_TD_RETRIES):
        p = {
            "symbol": "XAU/USD",
            "interval": interval,
            "outputsize": outputsize,
            "order": "ASC",
            "apikey": _td_get_key(),
        }
        resp = requests.get(
            "https://api.twelvedata.com/time_series", params=p, timeout=30
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "error":
            msg = data.get("message", "")
            if any(
                k in msg.lower()
                for k in (
                    "api key",
                    "invalid key",
                    "unauthorized",
                    "forbidden",
                    "access denied",
                )
            ):
                raise RuntimeError(f"Twelve Data API key error (permanent): {msg}")
            last_err = ValueError(f"Twelve Data time_series: {msg}")
            if attempt < _TD_RETRIES - 1:
                wait = 2 ** (attempt + 1)
                print(
                    f"[RETRY {attempt + 1}/{_TD_RETRIES}] Twelve Data time_series error — retry in {wait}s: {msg}"
                )
                time.sleep(wait)
                continue
            raise last_err
        values = data.get("values", [])
        if not values:
            return pd.DataFrame()
        df = pd.DataFrame(values)
        if "datetime" not in df.columns:
            raise ValueError(
                "Twelve Data time_series: missing 'datetime' column in response"
            )
        df.index = pd.to_datetime(df["datetime"])
        df = df.drop(columns=["datetime"])
        for col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df.columns = [c.capitalize() for c in df.columns]
        return df
    raise last_err


def fetch_indicators(interval: str = "1d", outputsize: int = 60) -> tuple:  ### Checked
    """
    ดึง indicator ทั้งหมดของ XAU/USD (Gold Spot) จาก Twelve Data สำหรับ 1 timeframe
    indicator ทุกตัวคำนวณโดย server Twelve Data — ไม่คำนวณเองในโปรแกรม
    ยกเว้น Fibonacci และ Spread ที่ต้องดึง OHLCV มาคำนวณ
    เนื่องจาก Twelve Data ไม่มี endpoint สำหรับสองตัวนี้
    คืน (ind_dict, ohlcv_df) — ผู้เรียกใช้ df ต่อได้โดยไม่ต้องเรียก _td_ohlcv() ซ้ำ
    เรียก indicator 6 ตัวแบบ parallel และ OHLCV แบบ parallel เพื่อลดเวลารอ
    """
    td_int = _TD_INTERVAL_MAP.get(interval, "1day")
    ind = {}

    def _fetch_rsi():
        v = _td_indicator("rsi", td_int, time_period=14)
        return {"RSI": float(v["rsi"])}

    def _fetch_ema():
        v14 = _td_indicator("ema", td_int, time_period=14)
        v30 = _td_indicator("ema", td_int, time_period=30)
        ema14 = float(v14["ema"])
        ema30 = float(v30["ema"])
        return {
            "EMA_14": ema14,
            "EMA_30": ema30,
            "MA_Signal": 1 if ema14 > ema30 else -1,
        }

    def _fetch_macd():
        v = _td_indicator(
            "macd", td_int, fast_period=12, slow_period=26, signal_period=9
        )
        return {
            "MACD_Line": float(v["macd"]),
            "MACD_Signal": float(v["macd_signal"]),
            "MACD_Histogram": float(v["macd_hist"]),
        }

    def _fetch_bbands():
        v = _td_indicator("bbands", td_int, time_period=20, sd=2)
        return {
            "BB_Upper": float(v["upper_band"]),
            "BB_Mid": float(v["middle_band"]),
            "BB_Lower": float(v["lower_band"]),
        }

    def _fetch_atr():
        v = _td_indicator("atr", td_int, time_period=14)
        return {"ATR_14": float(v["atr"])}

    def _fetch_ohlcv():
        return _td_ohlcv(td_int, outputsize=outputsize)

    tasks = [
        _fetch_rsi,
        _fetch_ema,
        _fetch_macd,
        _fetch_bbands,
        _fetch_atr,
        _fetch_ohlcv,
    ]
    df = None
    with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
        futures = {executor.submit(fn): fn.__name__ for fn in tasks}
        for future in as_completed(futures):
            result = future.result()  # re-raises exception จาก thread
            if isinstance(result, pd.DataFrame):
                df = result
            else:
                ind.update(result)

    if df is None or df.empty:
        raise ValueError(f"fetch_indicators: ไม่มีข้อมูล OHLCV สำหรับ interval={td_int}")

    ind["Close"] = float(df["Close"].iloc[-1])
    ind["Open"] = float(df["Open"].iloc[-1])
    ind["High"] = float(df["High"].iloc[-1])
    ind["Low"] = float(df["Low"].iloc[-1])

    # Fibonacci (swing high/low จาก outputsize แท่ง) — หา support/resistance
    hi = float(df["High"].max())
    lo = float(df["Low"].min())
    diff = hi - lo
    ind["Fibo_50"] = round(hi - diff * 0.50, 2)
    ind["Fibo_61_8"] = round(hi - diff * 0.618, 2)

    # Spread — ความกว้าง candle ปัจจุบัน และค่าเฉลี่ย 14 แท่ง
    spreads = df["High"] - df["Low"]
    ind["Spread"] = float(spreads.iloc[-1])
    ind["Avg_Spread"] = float(spreads.rolling(14).mean().iloc[-1])

    return ind, df


def fetch_indicators_scalping(interval: str = "5m") -> dict:
    """
    ดึง indicator เฉพาะที่ใช้ใน Quota Filler / scalping (Phase 2)
    ใช้เพียง 3 API calls แทน 8 calls ของ fetch_indicators() เต็มรูปแบบ:
      1. RSI(14)          — ดู Oversold/Overbought
      2. BBands(20,2)     — ดูการแตะขอบ Band
      3. OHLCV (1 candle) — ดึง Close price ปัจจุบัน
    หมายเหตุ: ATR_14 / Fibo / Spread ไม่มีใน scalping — validator ใช้ row หลัก (30m) แทน
    """
    td_int = _TD_INTERVAL_MAP.get(interval, "5min")
    ind: dict = {}

    v = _td_indicator("rsi", td_int, time_period=14)
    ind["RSI"] = float(v["rsi"])

    v = _td_indicator("bbands", td_int, time_period=20, sd=2)
    ind["BB_Upper"] = float(v["upper_band"])
    ind["BB_Mid"] = float(v["middle_band"])
    ind["BB_Lower"] = float(v["lower_band"])

    df = _td_ohlcv(td_int, outputsize=1)
    if not df.empty:
        ind["Close"] = float(df["Close"].iloc[-1])
        ind["Open"] = float(df["Open"].iloc[-1])
        ind["High"] = float(df["High"].iloc[-1])
        ind["Low"] = float(df["Low"].iloc[-1])

    return ind


# --- 2C. Macro Data (Twelve Data) ---

_macro_cache: dict = {"data": None, "expires": None}
_macro_cache_lock = threading.Lock()


def fetch_macro_data():  ### Checked
    """
    ดึงตัวชี้วัดมหภาคจาก yfinance
    - DXY          : ดัชนีค่าเงินดอลลาร์ (แข็ง → ทองลง)
    - VIX          : ดัชนีความกลัวตลาด (สูง → ทองขึ้น)
    - US_10Y_Yield : อัตราผลตอบแทนพันธบัตรสหรัฐ 10 ปี (สูง → ทองลง)
    - USD_THB      : อัตราแลกเปลี่ยน (บาทอ่อน → ทองไทยแพงขึ้น)
    คำนวณ ROC (%) ของ DXY และ USD_THB เพิ่มด้วย
    """
    global _macro_cache
    with _macro_cache_lock:
        now = now_thai()
        if _macro_cache["data"] and _macro_cache["expires"] and now < _macro_cache["expires"]:
            print(f"[MACRO] cache hit — หมดอายุใน {(_macro_cache['expires'] - now).total_seconds()/60:.0f} min")
            return _macro_cache["data"]

    import yfinance as yf

    symbols = {
        "DXY": "DX-Y.NYB",
        "VIX": "^VIX",
        "US_10Y_Yield": "^TNX",
        "USD_THB": "USDTHB=X",
    }
    macro = {}
    for key, symbol in symbols.items():
        try:
            hist = yf.Ticker(symbol).history(period="5d", interval="1d")
            if not hist.empty:
                current = hist["Close"].iloc[-1]
                prev = hist["Close"].iloc[-2] if len(hist) >= 2 else current
                macro[key] = round(float(current), 4)
                if key == "DXY" and prev != 0:
                    macro["ROC_DXY"] = round(((current - prev) / prev) * 100, 4)
                if key == "USD_THB" and prev != 0:
                    macro["ROC_USD_THB"] = round(((current - prev) / prev) * 100, 4)
            else:
                macro[key] = "N/A"
        except Exception as e:
            macro[key] = "N/A"
            print(f"[WARN] Cannot fetch {key}: {e}")

    with _macro_cache_lock:
        _macro_cache = {"data": macro, "expires": now_thai() + timedelta(minutes=60)}
    print("[MACRO] fetched fresh — cache 60 min")
    return macro


# ==========================================
# 3. NEWS FETCHING (3 Sources) — with cache
# ==========================================
_news_cache: dict = {}
_news_cache_lock = threading.Lock()


def _db_save_news(key: str, data: list, expires: datetime):
    conn = None
    try:
        conn = _get_db()
        ph = "%s" if _DB_IS_POSTGRES else "?"
        sql = (
            (
                f"INSERT INTO news_cache (key, data, expires) VALUES ({ph},{ph},{ph})"
                f" ON CONFLICT (key) DO UPDATE SET data=EXCLUDED.data, expires=EXCLUDED.expires"
            )
            if _DB_IS_POSTGRES
            else (
                f"INSERT OR REPLACE INTO news_cache (key, data, expires) VALUES ({ph},{ph},{ph})"
            )
        )
        params = (key, json.dumps(data, ensure_ascii=False), expires.isoformat())
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)
        conn.commit()
        # ลบ rows ที่หมดอายุเพื่อไม่ให้ table โตไม่มีที่สิ้นสุด
        _db_cleanup_news(conn)
    except Exception as e:
        print(f"[WARN] news_cache save error: {e}")
    finally:
        if conn:
            conn.close()


def _db_cleanup_news(conn):
    """ลบ rows ที่ expires < now ออกจาก news_cache table"""
    try:
        now_iso = now_thai().isoformat()
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM news_cache WHERE expires < %s", (now_iso,))
        else:
            conn.execute("DELETE FROM news_cache WHERE expires < ?", (now_iso,))
    except Exception as e:
        print(f"[WARN] news_cache cleanup error: {e}")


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
    with _news_cache_lock:
        # 1. in-memory
        entry = _news_cache.get(key)
        if entry and now_thai() < entry["expires"]:
            print(f"[CACHE] {key} — memory hit")
            return entry["data"]

    # 2. DB (survives restarts) — อ่าน DB นอก lock เพราะ I/O อาจช้า
    db_data, db_expires = _db_load_news(key)
    if db_data is not None and now_thai() < db_expires:
        print(f"[CACHE] {key} — DB hit (expires {db_expires.strftime('%H:%M')})")
        with _news_cache_lock:
            _news_cache[key] = {"data": db_data, "expires": db_expires}
        return db_data

    # 3. fetch fresh
    try:
        data = fetch_fn()
        if data:
            expires = now_thai() + timedelta(minutes=ttl_minutes)
            with _news_cache_lock:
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


def _parse_pub_ts(date_str: str) -> datetime:
    """แปลง RFC 2822 pubDate จาก Yahoo RSS เป็น datetime ไทย — คืน None ถ้า parse ล้มเหลว"""
    try:
        from email.utils import parsedate_to_datetime

        dt_utc = parsedate_to_datetime(date_str)
        return dt_utc.astimezone(_TZ_THAI).replace(tzinfo=None)
    except Exception:
        return None


def get_yahoo_gold_news(limit=3):  ### Checked
    """ดึงข่าวทองคำจาก Yahoo Finance RSS (GC=F) โดยไม่ต้องใช้ yfinance"""
    try:
        import xml.etree.ElementTree as ET

        url = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC%3DF&region=US&lang=en-US"
        resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        results = []
        for item in root.findall(".//item")[:limit]:
            pub_raw = item.findtext("pubDate", "")
            results.append(
                {
                    "source": "Yahoo Finance",
                    "title": item.findtext("title", "No Title"),
                    "url": item.findtext("link", ""),
                    "date": pub_raw[:16],
                    "pub_ts": _parse_pub_ts(pub_raw),
                    "sentiment": None,
                }
            )
        return results
    except Exception as e:
        print(f"[WARN] Yahoo RSS error: {e}")
        return []


def get_finnhub_market_news(limit=3):  ### Checked
    """ดึงข่าวมหภาคจาก Finnhub"""
    try:
        url = f"https://finnhub.io/api/v1/news?category=general&token={FINNHUB_API_KEY}"
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            print(f"[WARN] Finnhub: HTTP {resp.status_code} — {resp.text[:200]}")
            return []
        body = resp.json()
        if not isinstance(body, list):
            print(f"[WARN] Finnhub: ได้รับ response ที่ไม่ใช่ list — {str(body)[:200]}")
            return []
        if not body:
            print("[WARN] Finnhub: API คืน list ว่าง (อาจ key หมดอายุ หรือ quota เต็ม)")
            return []
        results = []
        for item in body[:limit]:
            unix_ts = item.get("datetime")
            pub_dt = (
                datetime.fromtimestamp(unix_ts, tz=_TZ_THAI).replace(tzinfo=None)
                if isinstance(unix_ts, (int, float))
                else None
            )
            results.append(
                {
                    "source": item.get("source", "Finnhub"),
                    "title": item.get("headline", "No Title"),
                    "url": item.get("url", ""),
                    "date": str(unix_ts)[:10],
                    "pub_ts": pub_dt,
                    "sentiment": None,
                }
            )
        return results
    except Exception as e:
        print(f"[WARN] Finnhub error: {e}")
        return []


def fetch_all_news(limit_each=3):  ### Checked
    """รวมข่าวจาก Yahoo Finance (ทอง) และ Finnhub (มหภาค) ส่งให้ Gemini วิเคราะห์ sentiment เอง"""

    def fmt(items):
        if not items:
            return "No update"
        return " | ".join(f"[{n['date']}] {n['title']}" for n in items)

    return {
        "Yahoo_Gold": fmt(
            _cached("yahoo", 30, lambda: get_yahoo_gold_news(limit=limit_each))
        ),
        "Finnhub_Macro": fmt(
            _cached("finnhub", 60, lambda: get_finnhub_market_news(limit=limit_each))
        ),
    }


# ==========================================
# 4. SESSION & QUOTA MANAGEMENT
# ==========================================

# กำหนด session ตามเวลาไทย (24h)
# US session ข้ามเที่ยงคืน (18:00-01:59 วันถัดไป) — handled ใน get_current_session()
# วันธรรมดา: 02:00-05:59 ตลาดทองปิด (ช่วงระหว่าง US end กับ Asia start)
# วันจันทร์: 00:00-05:59 ปิด (ไม่มี overnight session จากอาทิตย์)
_SESSIONS_WEEKDAY = [
    {
        "name": "Asia",
        "start_h": 6,
        "start_m": 0,
        "end_h": 11,
        "end_m": 59,
        "style": "Thai Gold Arbitrage & Range",
        "quota_group": "Asia",
    },
    {
        "name": "Europe",
        "start_h": 12,
        "start_m": 0,
        "end_h": 17,
        "end_m": 59,
        "style": "Trend Breakout",
        "quota_group": "Europe",
    },
    {
        "name": "US",
        "start_h": 18,
        "start_m": 0,
        "end_h": 1,
        "end_m": 59,
        "style": "News-Driven Intelligence",
        "quota_group": "US",
        "crosses_midnight": True,
    },
]
_SESSIONS_WEEKEND = [
    {
        "name": "Saturday",
        "start_h": 9,
        "start_m": 30,
        "end_h": 17,
        "end_m": 30,
        "style": "Survival & Micro-Trading",
        "quota_group": "Saturday",
    },
    {
        "name": "Sunday",
        "start_h": 9,
        "start_m": 30,
        "end_h": 17,
        "end_m": 30,
        "style": "Survival & Micro-Trading",
        "quota_group": "Sunday",
    },
]


def _is_market_closed(now: datetime) -> bool:
    """ตลาดทองไทยปิด:
    - วันอาทิตย์        : ปิดนอก 09:30-17:30
    - วันเสาร์          : ปิดนอก 00:00-01:59 (ต่อจาก US ศุกร์) และ 09:30-17:30
    - วันจันทร์         : 00:00-05:59 (ไม่มี overnight จากอาทิตย์)
    - วันอังคาร-ศุกร์   : 02:00-05:59 (ระหว่าง US end กับ Asia start)
    """
    weekday = now.weekday()  # 0=Mon … 6=Sun
    total_min = now.hour * 60 + now.minute
    _sv_open = 9 * 60 + 30  # 09:30
    _sv_close = 17 * 60 + 30  # 17:30

    if weekday == 6:  # อาทิตย์
        return not (_sv_open <= total_min <= _sv_close)
    if weekday == 5:  # เสาร์ — เปิด 00:00-01:59 (US ข้ามคืน) + 09:30-17:30
        return not (total_min <= 119 or _sv_open <= total_min <= _sv_close)
    if weekday == 0:  # จันทร์ — ไม่มี overnight
        return total_min < 6 * 60
    # อังคาร-ศุกร์: US overnight 00:00-01:59 เปิด, 02:00-05:59 ปิด
    if total_min <= 119:
        return False
    if total_min <= 359:
        return True
    return False


def get_current_session(now: datetime = None) -> dict:
    """
    ตรวจสอบว่าตอนนี้อยู่ใน session ไหน และอยู่ใน phase อะไร
    Phase 1 = Alpha Hunter (60% แรก): score_threshold = ALPHA_SCORE_THRESHOLD
    Phase 2 = Quota Filler (40% หลัง): score_threshold = QUOTA_SCORE_THRESHOLD
    คืน None ถ้าอยู่นอก session ทุกช่วง

    Session schedule (Thai time):
      จ-ศ : Asia 06:00-11:59 | Europe 12:00-17:59 | US 18:00-01:59(+1)
      เสาร์: US overnight 00:00-01:59 + Saturday 09:30-17:30
      อาทิตย์: Sunday 09:30-17:30
    """
    if now is None:
        now = now_thai()

    weekday = now.weekday()  # 0=Mon … 6=Sun
    total_min = now.hour * 60 + now.minute
    _sv_open = 9 * 60 + 30  # 09:30
    _sv_close = 17 * 60 + 30  # 17:30

    # threshold ต่อ session — calibrate ให้สอดคล้องกับ score range จริงของแต่ละ session
    # US (mom_wt=1.8): range กว้างกว่า → ต้องการ score สูงกว่า เพื่อกันสัญญาณ noise
    # Asia/Sat/Sun (RSI-driven): range แคบกว่า → threshold ต่ำกว่าแต่ยังเลือกคัดพอควร
    _SESSION_THRESHOLDS = {
        "Asia":     {"alpha": 4, "quota": 3},  # range ~±15 — ต้องการ RSI + EMA ยืนยัน
        "Europe":   {"alpha": 4, "quota": 3},  # range ~±15 — สมดุล
        "US":       {"alpha": 5, "quota": 4},  # range ~±16 — London-NY Overlap volatile แต่ไม่กรอง noise มากเกินไป
        "Saturday": {"alpha": 4, "quota": 3},  # ตลาดบาง ต้องการแค่ signal พื้นฐาน
        "Sunday":   {"alpha": 4, "quota": 3},
    }

    def _build(name, style, s_start, s_end, is_wk, front_loaded=False, front_offset=60):
        q_start = s_start
        q_end = s_end
        total_s = (q_end - q_start).total_seconds()
        elapsed_s = max(0.0, min((now - q_start).total_seconds(), total_s))
        pct = elapsed_s / max(total_s, 1)
        phase = "alpha" if pct < 0.6 else "quota"
        _thr = _SESSION_THRESHOLDS.get(
            name, {"alpha": ALPHA_SCORE_THRESHOLD, "quota": QUOTA_SCORE_THRESHOLD}
        )
        score_thr = _thr["alpha"] if phase == "alpha" else _thr["quota"]
        remain = (q_end - now).total_seconds() / 60
        elapsed_min = elapsed_s / 60
        if front_loaded:
            # รอ front_offset นาทีแรกให้ตลาดตั้งทิศ แล้ว emergency window 60 นาที
            # Asia/Europe: offset=60 → emergency 07:00-08:00 / 13:00-14:00
            # Sat/Sun:     offset=210 → emergency 13:00-14:00 (09:30 + 3.5h)
            w = elapsed_min - front_offset
            if 0 <= w < EMERGENCY_MINUTES:
                w_remain = EMERGENCY_MINUTES - w
                is_final = w_remain < FINAL_EMERGENCY_MINUTES
                is_hard = FINAL_EMERGENCY_MINUTES <= w_remain < HARD_EMERGENCY_MINUTES
                is_soft = HARD_EMERGENCY_MINUTES <= w_remain < EMERGENCY_MINUTES
            else:
                is_final = is_hard = is_soft = False
        else:
            is_final = remain < FINAL_EMERGENCY_MINUTES
            is_hard = FINAL_EMERGENCY_MINUTES <= remain < HARD_EMERGENCY_MINUTES
            is_soft = HARD_EMERGENCY_MINUTES <= remain < EMERGENCY_MINUTES
        return {
            "name": name,
            "style": style,
            "start": s_start,
            "end": s_end,
            "quota_start": q_start,
            "quota_end": q_end,
            "quota_group": name,
            "is_weekend": is_wk,
            "phase": phase,
            "score_threshold": score_thr,
            "progress_pct": round(pct * 100, 1),
            "elapsed_min": round(elapsed_min, 1),
            "remaining_min": round(remain, 1),
            "is_emergency": is_soft or is_hard or is_final,
            "is_soft_emergency": is_soft,
            "is_hard_emergency": is_hard,
            "is_final_emergency": is_final,
            "front_loaded_emergency": front_loaded,
        }

    # ── อาทิตย์ ─────────────────────────────────────────────────────────────
    if weekday == 6:
        if _sv_open <= total_min <= _sv_close:
            ss = now.replace(hour=9, minute=30, second=0, microsecond=0)
            se = now.replace(hour=17, minute=30, second=59, microsecond=999999)
            return _build("Sunday", "Survival & Micro-Trading", ss, se, True, front_loaded=True, front_offset=210)
        return None

    # ── เสาร์ ────────────────────────────────────────────────────────────────
    if weekday == 5:
        if total_min <= 119:  # 00:00-01:59 ต่อจาก US ศุกร์
            prev = now - timedelta(days=1)
            ss = prev.replace(hour=18, minute=0, second=0, microsecond=0)
            se = now.replace(hour=1, minute=59, second=59, microsecond=999999)
            return _build("US", "News-Driven Intelligence", ss, se, False)
        if _sv_open <= total_min <= _sv_close:  # 09:30-17:30
            ss = now.replace(hour=9, minute=30, second=0, microsecond=0)
            se = now.replace(hour=17, minute=30, second=59, microsecond=999999)
            return _build("Saturday", "Survival & Micro-Trading", ss, se, True, front_loaded=True, front_offset=210)
        return None

    # ── อังคาร-ศุกร์ 00:00-01:59 = ช่วงท้าย US ของวันก่อน ────────────────
    if total_min <= 119 and weekday >= 1:
        prev = now - timedelta(days=1)
        ss = prev.replace(hour=18, minute=0, second=0, microsecond=0)
        se = now.replace(hour=1, minute=59, second=59, microsecond=999999)
        return _build("US", "News-Driven Intelligence", ss, se, False)

    # ── จ-ศ sessions ปกติ ────────────────────────────────────────────────────
    if 6 * 60 <= total_min <= 11 * 60 + 59:  # Asia 06:00-11:59
        ss = now.replace(hour=6, minute=0, second=0, microsecond=0)
        se = now.replace(hour=11, minute=59, second=59, microsecond=999999)
        return _build("Asia", "Thai Gold Arbitrage & Range", ss, se, False, front_loaded=True)

    if 12 * 60 <= total_min <= 17 * 60 + 59:  # Europe 12:00-17:59
        ss = now.replace(hour=12, minute=0, second=0, microsecond=0)
        se = now.replace(hour=17, minute=59, second=59, microsecond=999999)
        _sess = _build("Europe", "Trend Breakout", ss, se, False, front_loaded=True)
        # Special override: 13/5/2026 17:00-17:59 → force emergency ช่วงบ่าย
        if now.year == 2026 and now.month == 5 and now.day == 13 and now.hour == 17:
            _remain = _sess["remaining_min"]
            _is_final = _remain < FINAL_EMERGENCY_MINUTES
            _is_hard = FINAL_EMERGENCY_MINUTES <= _remain < HARD_EMERGENCY_MINUTES
            _is_soft = not _is_final and not _is_hard
            _sess.update({
                "is_emergency": True,
                "is_soft_emergency": _is_soft,
                "is_hard_emergency": _is_hard,
                "is_final_emergency": _is_final,
            })
            print(f"[SPECIAL] 13/5/2026 17:{now.minute:02d} — force emergency (remain={_remain:.0f} min)")
        return _sess

    if total_min >= 18 * 60:  # US 18:00-23:59 (เริ่มต้น)
        nxt = now + timedelta(days=1)
        ss = now.replace(hour=18, minute=0, second=0, microsecond=0)
        se = nxt.replace(hour=1, minute=59, second=59, microsecond=999999)
        return _build("US", "News-Driven Intelligence", ss, se, False)

    return None  # 02:00-05:59 หรือ จันทร์ 00:00-05:59 — ตลาดปิด


def get_session_trade_count(session_start: datetime, session_end: datetime) -> int:
    """นับจำนวน trade ที่ user execute จริงใน quota window
    อ่านจาก transactions (user-recorded actual trades)
    signal ที่ไม่ได้กดไม่นับ — double BUY prevention ใช้ _get_pending_position_from_trades() แยก
    """
    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    try:
        conn = _get_db()
        q = (
            f"SELECT COUNT(*) FROM transactions WHERE type IN ('BUY','SELL')"
            f" AND timestamp >= {ph} AND timestamp <= {ph}"
        )
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(q, (session_start.isoformat(), session_end.isoformat()))
                return cur.fetchone()[0]
        else:
            row = conn.execute(q, (session_start.isoformat(), session_end.isoformat())).fetchone()
            return row[0] if row else 0
    except Exception as e:
        print(f"[WARN] get_session_trade_count: {e}")
        return 0
    finally:
        if conn:
            conn.close()


def _get_pending_position_from_trades(session_start: datetime) -> tuple:
    """
    ตรวจว่ามี BUY signal ที่ generate แล้วแต่ยังไม่มี SELL ตามมาตั้งแต่ต้น session
    ใช้เมื่อ total_gold=0 จาก transactions (user ยังไม่ record) แต่อาจมี position จริง
    คืน (has_position: bool, last_buy_timestamp: str|None)
    """
    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    try:
        conn = _get_db()
        q_buy = (
            f"SELECT COUNT(*), MAX(timestamp) FROM trades"
            f" WHERE action='BUY' AND timestamp >= {ph}"
        )
        q_sell = f"SELECT COUNT(*) FROM trades WHERE action='SELL' AND timestamp >= {ph}"
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(q_buy, (session_start.isoformat(),))
                r = cur.fetchone()
                buys, last_buy_ts = (r[0] or 0, r[1])
                cur.execute(q_sell, (session_start.isoformat(),))
                sells = cur.fetchone()[0] or 0
        else:
            r = conn.execute(q_buy, (session_start.isoformat(),)).fetchone()
            buys, last_buy_ts = (r[0] or 0, r[1]) if r else (0, None)
            sells = conn.execute(q_sell, (session_start.isoformat(),)).fetchone()[0] or 0
        return buys > sells, last_buy_ts
    except Exception as e:
        print(f"[WARN] _get_pending_position_from_trades: {e}")
        return False, None
    finally:
        if conn:
            conn.close()


def check_spread_limit(gold_price: dict) -> tuple:
    """
    ตรวจ spread ของฮั่วเซ่งเฮง (buy - sell)
    คืน (ok: bool, spread_thb: float)
    ok = False หมายถึง spread กว้างผิดปกติ ควรระงับการเทรด
    """
    if not gold_price:
        return True, 0.0
    spread = abs(float(gold_price.get("buy", 0)) - float(gold_price.get("sell", 0)))
    return spread <= SPREAD_LIMIT_THB, round(spread, 2)


def _calc_realized_pnl(since_iso: str) -> float:
    """
    คำนวณ realized P&L จาก SELL transactions ตั้งแต่ since_iso
    แต่ละ SELL จับคู่กับ BUY ล่าสุดก่อนหน้า (by id) แทนการใช้ avg_cost ตัวเดียว
    ป้องกัน bug: avg_cost ณ ปัจจุบัน ≠ avg_cost ณ เวลาที่ขาย
    """
    ph = "%s" if _DB_IS_POSTGRES else "?"
    # correlated subquery: หา BUY ล่าสุดก่อน SELL แต่ละตัว (by id — ไม่ขึ้นกับ timestamp resolution)
    q = f"""
        SELECT s.gold_weight,
               s.price_per_unit AS sell_price,
               (SELECT b.price_per_unit FROM transactions b
                WHERE b.type = 'BUY' AND b.id < s.id
                ORDER BY b.id DESC LIMIT 1) AS buy_price
        FROM transactions s
        WHERE s.type = 'SELL' AND s.timestamp >= {ph}
        ORDER BY s.id
    """
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(q, (since_iso,))
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(q, (since_iso,)).fetchall()]
    except Exception as e:
        print(f"[WARN] _calc_realized_pnl: {e}")
        return 0.0
    finally:
        if conn:
            conn.close()

    pnl = 0.0
    for r in rows:
        buy_price = r.get("buy_price")
        if buy_price is None:
            continue  # ไม่มี BUY ก่อนหน้า — ข้ามไป
        pnl += (float(r["sell_price"]) - float(buy_price)) * float(r["gold_weight"])
    return round(pnl, 2)


def get_session_pnl(session_start_iso: str, avg_cost: float = 0.0) -> float:
    """
    คำนวณ realized P&L ตั้งแต่ต้น session ปัจจุบัน
    แต่ละ SELL จับคู่กับ BUY ล่าสุดก่อนหน้า (avg_cost parameter เก็บไว้เพื่อ backward compat)
    """
    return _calc_realized_pnl(session_start_iso)


def get_daily_pnl(avg_cost: float = 0.0) -> float:
    """
    คำนวณ realized P&L วันนี้จาก transactions จริง (บาท)
    แต่ละ SELL จับคู่กับ BUY ล่าสุดก่อนหน้า (avg_cost parameter เก็บไว้เพื่อ backward compat)
    """
    today_start = (
        now_thai().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    )
    return _calc_realized_pnl(today_start)


def compute_sl_tp(
    action: str, price: float, atr: float = 0, session_name: str = None, spread_thb: float = 0
) -> tuple:
    """
    คำนวณ SL และ TP แบบ fixed distance (ไม่ใช้ ATR)
    SL = MIN_SL_DISTANCE_THB = 150 THB → ขาดทุน net ~5 บาท (spread 100)
    TP = MIN_TP_DISTANCE_THB = 150 THB → กำไร net ~1 บาท (spread 100)
    anchor ที่ BID เพื่อให้ distance วัดจาก market move จริง
    """
    bid = price - spread_thb if action == "BUY" else price + spread_thb
    if action == "BUY":
        sl = round(bid - MIN_SL_DISTANCE_THB, 2)
        tp = round(bid + MIN_TP_DISTANCE_THB, 2)
    elif action == "SELL":
        sl = round(bid + MIN_SL_DISTANCE_THB, 2)
        tp = round(bid - MIN_TP_DISTANCE_THB, 2)
    else:
        sl, tp = 0.0, 0.0
    return sl, tp


def get_open_position_age() -> float:
    """
    คืนอายุของ position ที่เปิดอยู่ในหน่วยนาที
    อ่านจาก transactions ก่อน ถ้าไม่มี → fallback ไปดู trades (pending signal)
    คืน 0.0 ถ้าไม่มี position เปิดอยู่
    """
    portfolio = fetch_portfolio()
    conn = None
    try:
        conn = _get_db()
        if portfolio.get("total_gold", 0) > 0:
            # มี position ใน transactions → ใช้ timestamp BUY ล่าสุดจาก transactions
            if _DB_IS_POSTGRES:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        "SELECT timestamp FROM transactions WHERE type='BUY' ORDER BY id DESC LIMIT 1"
                    )
                    row = cur.fetchone()
            else:
                row = conn.execute(
                    "SELECT timestamp FROM transactions WHERE type='BUY' ORDER BY id DESC LIMIT 1"
                ).fetchone()
        else:
            # ไม่มี transactions → fallback: ดู BUY signal ล่าสุดจาก trades ที่ยังไม่มี SELL ตาม
            if _DB_IS_POSTGRES:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        "SELECT timestamp FROM trades WHERE action='BUY' ORDER BY id DESC LIMIT 1"
                    )
                    buy_row = cur.fetchone()
                    buy_ts = buy_row["timestamp"] if buy_row else None
                    if buy_ts:
                        cur.execute(
                            "SELECT COUNT(*) FROM trades WHERE action='SELL' AND timestamp >= %s",
                            (buy_ts,),
                        )
                        has_sell = cur.fetchone()[0] > 0
                    else:
                        has_sell = True
            else:
                buy_row = conn.execute(
                    "SELECT timestamp FROM trades WHERE action='BUY' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                buy_ts = buy_row[0] if buy_row else None
                if buy_ts:
                    has_sell = (
                        conn.execute(
                            "SELECT COUNT(*) FROM trades WHERE action='SELL' AND timestamp >= ?",
                            (buy_ts,),
                        ).fetchone()[0]
                        > 0
                    )
                else:
                    has_sell = True
            row = buy_row if (buy_ts and not has_sell) else None
        if row:
            ts_val = row["timestamp"] if isinstance(row, dict) else row[0]
            if ts_val:
                opened_at = datetime.fromisoformat(ts_val)
                age_minutes = (now_thai() - opened_at).total_seconds() / 60
                return round(age_minutes, 1)
    except Exception as e:
        print(f"[WARN] get_open_position_age: {e}")
    finally:
        if conn:
            conn.close()
    return 0.0


# ==========================================
# 4b. HIGHER TIMEFRAME BIAS (4h / 1h)
# ==========================================

# TTL cache: 1h candle เปลี่ยนทุก 60 นาที — cache 30 นาที เพื่อให้ bias ทัน intraday
_htf_cache: dict = {"data": None, "expires": None}
_HTF_CACHE_TTL_MIN = int(os.getenv("HTF_CACHE_TTL_MIN", "30"))


def fetch_htf_bias() -> dict:
    """
    ดึง EMA(14/30) จาก 4h และ 1h เพื่อกำหนด Directional Bias
    - 1h = "ตอนนี้ใน session นี้ เทรนด์เป็นยังไง" (intraday — จับ bounce ได้เร็ว)
    - 4h = "วันนี้โดยรวม เทรนด์เป็นยังไง" (day bias)
    แทน 1d เพราะ 1d stale จากเมื่อวาน — ไม่สะท้อน intraday reversal
    คืน dict: { "4h": {...}, "1h": {...}, "bias": "BULLISH"|"BEARISH"|"NEUTRAL" }

    API calls: 2 calls × 2 timeframes = 4 calls
    Cache TTL: HTF_CACHE_TTL_MIN (default 30 นาที) → 1h candle อัปเดตทุกชั่วโมง
    """
    global _htf_cache
    if (
        _htf_cache["data"] is not None
        and _htf_cache["expires"]
        and now_thai() < _htf_cache["expires"]
    ):
        print(
            f"[CACHE] HTF bias — memory hit (expires {_htf_cache['expires'].strftime('%H:%M')})"
        )
        return _htf_cache["data"]

    result = {}
    for tf in ("4h", "1h"):
        try:
            td_int = _TD_INTERVAL_MAP[tf]
            ema14 = float(_td_indicator("ema", td_int, time_period=14)["ema"])
            ema30 = float(_td_indicator("ema", td_int, time_period=30)["ema"])
            result[tf] = {
                "EMA_14": ema14,
                "EMA_30": ema30,
                "MA_Signal": 1 if ema14 > ema30 else -1,
            }
        except Exception as e:
            print(f"[WARN] HTF bias {tf}: {e}")
            result[tf] = None

    # คำนวณ overall bias จาก 4h + 1h
    # EMA crossover weight=2 per timeframe — range -4 to +4
    # threshold ≥+3 / ≤-3: ต้องทั้ง 4h และ 1h ชี้ทิศเดียวกันจึงผ่าน (4h=+2, 1h=+2 → net=+4 BULLISH)
    net = 0
    for tf in ("4h", "1h"):
        if result.get(tf):
            net += result[tf]["MA_Signal"] * 2

    bias = "BULLISH" if net >= 3 else "BEARISH" if net <= -3 else "NEUTRAL"
    result["bias"] = bias

    _htf_cache = {
        "data": result,
        "expires": now_thai() + timedelta(minutes=_HTF_CACHE_TTL_MIN),
    }
    print(f"[CACHE] HTF bias cached for {_HTF_CACHE_TTL_MIN} min — bias={bias}")
    return result


def generate_htf_state(htf: dict) -> str:
    """
    สร้าง prompt section สำหรับ Higher Timeframe Bias
    เพิ่มเป็น section ก่อน TECHNICAL STATE เพื่อให้ AI กรอง trade สวน trend ใหญ่
    """
    bias = htf.get("bias", "NEUTRAL")
    bias_emoji = "📈" if bias == "BULLISH" else "📉" if bias == "BEARISH" else "➡️"

    lines = [f"# 0. HIGHER TIMEFRAME BIAS (Directional Filter) {bias_emoji} {bias}"]
    lines.append(
        "ถ้า HTF Bias = BEARISH → ระวัง BUY ยกเว้นมี signal ชัดเจนจาก RSI/MACD หรืออยู่ใน EMERGENCY mode"
    )
    lines.append(
        "ถ้า HTF Bias = BULLISH → ระวัง SELL ยกเว้นมี signal ชัดเจนหรืออยู่ใน EMERGENCY mode"
    )
    lines.append("")

    for tf in ("4h", "1h"):
        d = htf.get(tf)
        if d:
            _ma_dir = "EMA14>EMA30 (BULL)" if d["MA_Signal"] == 1 else "EMA14<EMA30 (BEAR)"
            lines.append(
                f"{tf.upper()}: EMA14={d['EMA_14']:.2f} EMA30={d['EMA_30']:.2f} [{_ma_dir}]"
            )
        else:
            lines.append(f"{tf.upper()}: N/A")

    return "\n".join(lines)


# ==========================================
# 5. STATE GENERATORS — Prompt Sections
# ==========================================
def _detect_market_regime(row) -> str:
    """
    ตรวจสอบ market regime จาก BB width + EMA spread
    TRENDING : BB กว้าง (> 1% ของราคา) หรือ EMA ห่างกัน (> 0.3%) — ใช้ EMA+MACD นำ
    RANGING  : BB แคบ + EMA ใกล้กัน — ใช้ RSI+BB นำ
    """
    price = float(row.get("Close") or 0)
    bb_upper = float(row.get("BB_Upper") or 0)
    bb_lower = float(row.get("BB_Lower") or 0)
    ema14 = float(row.get("EMA_14") or 0)
    ema30 = float(row.get("EMA_30") or 0)

    if price <= 0:
        return "UNKNOWN"

    bb_width_pct = (
        (bb_upper - bb_lower) / price * 100 if (bb_upper > 0 and bb_lower > 0) else 0
    )
    ema_spread_pct = abs(ema14 - ema30) / ema30 * 100 if ema30 > 0 else 0

    if bb_width_pct > 1.0 or ema_spread_pct > 0.3:
        return "TRENDING"
    return "RANGING"


def generate_tech_state(row):
    def _f(key, default=0.0):
        return float(row.get(key) or default)

    spread = _f("Spread")
    avg_spread = _f("Avg_Spread")
    spread_label = (
        "WIDE" if (avg_spread > 0 and spread > avg_spread * 1.5) else "Normal"
    )
    regime = _detect_market_regime(row)
    regime_hint = (
        "→ EMA+MACD นำ | RSI เป็นข้อมูลเสริม ไม่ใช่ตัวตัดสิน | Walking the Bands ได้ใน strong trend"
        if regime == "TRENDING"
        else "→ RSI+BB นำ | RSI>70 = overbought จริง, BB_Upper = reversal"
        if regime == "RANGING"
        else ""
    )
    return f"""# 1. TECHNICAL STATE (30m)
Price={_f("Close"):.2f} RSI={_f("RSI"):.2f} EMA14={_f("EMA_14"):.2f} EMA30={_f("EMA_30"):.2f}
MACDhist={_f("MACD_Histogram"):.4f}
BB_Upper={_f("BB_Upper"):.2f} BB_Lower={_f("BB_Lower"):.2f} ATR={_f("ATR_14"):.2f}
Fibo50={_f("Fibo_50"):.2f} Fibo61.8={_f("Fibo_61_8"):.2f}
Spread={spread:.2f} AvgSpread={avg_spread:.2f} [{spread_label}]
Regime={regime} {regime_hint}""".strip()


def generate_scalping_state(row_5m: dict) -> str:
    """
    สร้าง prompt section สำหรับ 5m scalping data (Phase 2 Quota Filler)
    แสดงเฉพาะ field ที่ fetch_indicators_scalping() ดึงมาจริง:
    RSI, BBands, OHLCV — ไม่แสดง EMA/MACD/ATR/Fibo ที่ไม่มีข้อมูล
    """

    def _f(key, default=0.0):
        return float(row_5m.get(key) or default)

    return (
        f"# 1b. SCALPING STATE (5m)\n"
        f"Price={_f('Close'):.2f} Open={_f('Open'):.2f} "
        f"High={_f('High'):.2f} Low={_f('Low'):.2f}\n"
        f"RSI={_f('RSI'):.2f} "
        f"BB_Upper={_f('BB_Upper'):.2f} BB_Mid={_f('BB_Mid'):.2f} BB_Lower={_f('BB_Lower'):.2f}"
    )


def generate_macro_state(macro):
    return f"""# 2. MACRO STATE
DXY={macro.get("DXY", "N/A")} DXY_ROC={macro.get("ROC_DXY", "N/A")}
USDTHB={macro.get("USD_THB", "N/A")} USDTHB_ROC={macro.get("ROC_USD_THB", "N/A")}
US10Y={macro.get("US_10Y_Yield", "N/A")} VIX={macro.get("VIX", "N/A")}""".strip()


def _gemini_sentiment(items: list) -> list:
    """
    ส่งข่าวทั้งหมดให้ Gemini (GEMINI_SENTIMENT_MODEL) วิเคราะห์ sentiment
    ในบริบท Gold (XAU/USD) — แยกจาก trading decision model ใน Section 8
    คืน list ของ int score -2 ถึง +2 ตามลำดับ
    fallback เป็น 0 ทั้งหมดถ้า Gemini ล้มเหลว
    """
    if not items:
        return []

    results = [0] * len(items)
    try:
        from google.genai import types

        news_list = "\n".join(
            f"{i + 1}. [{item.get('source', '?')}] {item['title']}"
            for i, item in enumerate(items)
        )

        prompt = f"""You are a gold market analyst. Score each headline's impact on Gold (XAU/USD) price.

+2 (Strong Bullish): war/conflict escalation, Fed rate cut, central bank gold buying, systemic crisis
+1 (Bullish): mild safe-haven demand, USD softness, inflation uptick
 0 (Neutral): unrelated news, ambiguous, mixed signals
-1 (Bearish): mild risk-on sentiment, slight USD strength
-2 (Strong Bearish): ceasefire/peace deal, strong risk-on rally, Fed rate hike, very strong economic data

Headlines:
{news_list}

Return ONLY a JSON array of integers with exactly {len(items)} elements. Example: [2,0,-1]
No explanation, no markdown."""

        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model=GEMINI_SENTIMENT_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                http_options=types.HttpOptions(timeout=30000)
            ),
        )
        raw = response.text.strip()
        match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
        if match:
            raw = match.group(1).strip()

        parsed = json.loads(raw)
        if isinstance(parsed, list) and len(parsed) == len(items):
            results = [max(-2, min(2, int(s))) for s in parsed]
            print(f"[SENTIMENT] Gemini ({GEMINI_SENTIMENT_MODEL}): {results}")
            return results
        print(f"[WARN] Gemini sentiment: response length {len(parsed)} != {len(items)}")

    except Exception as e:
        print(f"[WARN] Gemini sentiment error: {e} — fallback 0")

    return results


def fetch_news_with_sentiment(limit_each=4) -> dict:
    """
    ดึงข่าวจาก Yahoo/Finnhub (ผ่าน cache ของ Section 3)
    วิเคราะห์ sentiment ด้วย Gemini (GEMINI_SENTIMENT_MODEL) แล้วคืน structured dict
    Format: {
        'Yahoo_Gold':    [{'source','title','url','date','sentiment'}, ...],
        'Finnhub_Macro': [{'source','title','url','date','sentiment'}, ...],
        'sentiment_score': int  # net score สำหรับใช้ใน Section 6 scoring
    }
    """
    yahoo_items = list(
        _cached("yahoo", 30, lambda: get_yahoo_gold_news(limit=limit_each))
    )
    finnhub_items = list(
        _cached("finnhub", 60, lambda: get_finnhub_market_news(limit=limit_each))
    )

    # Item 7: Stale News Filter — ข่าว > 2h: น้ำหนักครึ่ง; > 4h: ไม่นับ
    now_t = now_thai()

    def _news_weight(item: dict) -> float:
        pub = item.get("pub_ts")
        if not isinstance(pub, datetime):
            return 1.0  # ไม่รู้อายุ → ถือว่าสด
        age_h = (now_t - pub).total_seconds() / 3600
        if age_h > 4:
            item["_stale"] = "ignore"
            return 0.0
        if age_h > 2:
            item["_stale"] = "half"
            return 0.5
        return 1.0

    all_items = yahoo_items + finnhub_items
    weights = [_news_weight(it) for it in all_items]

    # ส่งเฉพาะข่าวที่ยังไม่หมดอายุให้ Gemini วิเคราะห์
    active_items = [it for it, w in zip(all_items, weights) if w > 0]
    sentiments_act = _gemini_sentiment(active_items)

    # relevance multiplier: Yahoo Gold ×1.5 (direct gold news), Finnhub ×1.0 (macro)
    n_yahoo = len(yahoo_items)
    relevance = [1.5] * n_yahoo + [1.0] * len(finnhub_items)

    # แมป sentiment กลับ (ข่าวที่ ignore ได้ score 0)
    sent_iter = iter(sentiments_act)
    scores = []
    for it, w, rel in zip(all_items, weights, relevance):
        if w > 0:
            s = next(sent_iter)
            it["sentiment"] = s
            scores.append(s * w * rel)
        else:
            it["sentiment"] = 0
            scores.append(0.0)

    net_score = int(round(sum(scores)))

    return {
        "Yahoo_Gold": yahoo_items,
        "Finnhub_Macro": finnhub_items,
        "sentiment_score": net_score,
    }


def generate_news_state(news: dict) -> str:
    """
    สร้าง prompt section สำหรับ Section 6
    รับ dict จาก fetch_news_with_sentiment()
    แสดง sentiment จริงของแต่ละข่าวและ net score รวม
    """

    def _score_label(score: int) -> str:
        if score >= 2:
            return "Strong Bullish"
        if score == 1:
            return "Bullish"
        if score == -1:
            return "Bearish"
        if score <= -2:
            return "Strong Bearish"
        return "Neutral"

    def fmt_items(items: list) -> str:
        if not items:
            return "  No update"
        lines = []
        for n in items:
            score = n.get("sentiment", 0)
            if not isinstance(score, int):
                score = 0
            label = _score_label(score)
            stale = n.get("_stale", "")
            suffix = (
                " [STALE>4h, ignored]"
                if stale == "ignore"
                else " [STALE>2h, ×0.5]"
                if stale == "half"
                else ""
            )
            lines.append(f"  [{n['date']}] {n['title']} → {label} ({score:+d}){suffix}")
        return "\n".join(lines)

    yahoo_items = news.get("Yahoo_Gold", [])
    finnhub_items = news.get("Finnhub_Macro", [])
    net_score = news.get("sentiment_score", 0)
    overall = "Bullish" if net_score > 0 else "Bearish" if net_score < 0 else "Neutral"

    return f"""# 3. NEWS SENTIMENT (FinBERT — ProsusAI/finbert)
- Overall sentiment score: {net_score:+d} → {overall}

Yahoo/Gold:
{fmt_items(yahoo_items)}

Finnhub/Macro:
{fmt_items(finnhub_items)}""".strip()


def generate_session_state(
    session: dict,
    trade_count: int,
    position_age_min: float = 0.0,
    has_position: bool = False,
) -> str:
    """
    สร้าง prompt section # 6 SESSION CONTEXT
    - แจ้ง AI ว่าอยู่ใน session อะไร phase อะไร quota เท่าไร
    - แจ้ง emergency เมื่อเหลือเวลาน้อยแต่ยังขาด quota
    - แจ้ง time-based exit เมื่อ position เปิดค้างนานเกิน TIME_EXIT_MINUTES
    """
    if session is None:
        return "# 6. SESSION CONTEXT\nOutside all sessions — no active trading window."

    phase_label = (
        "Phase 1: Alpha Hunter"
        if session["phase"] == "alpha"
        else "Phase 2: Quota Filler"
    )
    quota_status = f"{trade_count}/{QUOTA_MIN_TRADES}"
    remaining = session["remaining_min"]

    lines = [
        "# 6. SESSION CONTEXT",
        f"Session   : {session['name']} | {session['style']}",
        f"Phase     : {phase_label} (elapsed {session['progress_pct']:.0f}%)",
        f"Remaining : {remaining:.0f} min",
        f"Quota     : {quota_status} trades (target ≥ {QUOTA_MIN_TRADES} per session)",
    ]

    if session["is_weekend"]:
        lines.append(
            "Weekend   : SURVIVAL mode — minimum size only, no aggressive positions"
        )

    if session["is_emergency"] and trade_count < QUOTA_MIN_TRADES:
        shortage = QUOTA_MIN_TRADES - trade_count
        is_final = session.get("is_final_emergency", False)
        is_hard = session.get("is_hard_emergency", False)
        fresh_pos = has_position and position_age_min < EMERGENCY_MINUTES

        if is_final:
            if has_position:
                # มี position อยู่ → force SELL ปิดก่อน session จบ
                lines.append(
                    f"🔴 FINAL EMERGENCY: {remaining:.0f} min left, quota {trade_count}/{QUOTA_MIN_TRADES}. "
                    f"MUST SELL NOW to close position. SL={FINAL_SL_THB} THB / TP={FINAL_TP_THB} THB. Override all rules."
                )
            else:
                # ไม่มี position → ไม่เปิด BUY ใหม่ใน 5 นาทีสุดท้าย เพราะเวลาไม่พอ BUY+SELL ทัน
                lines.append(
                    f"🔴 FINAL EMERGENCY: {remaining:.0f} min left, quota {trade_count}/{QUOTA_MIN_TRADES}. "
                    f"No open position — HOLD (เวลาไม่พอ BUY+SELL ก่อน session จบ)."
                )
        elif fresh_pos:
            # เพิ่งซื้อใน session นี้ — รอ tight SL/TP ทำงาน
            lines.append(
                f"⚠️  EMERGENCY: {remaining:.0f} min left, quota {trade_count}/{QUOTA_MIN_TRADES}. "
                f"Position is fresh ({position_age_min:.0f} min old) — DO NOT force SELL. "
                f"System applied SL={EMERGENCY_SL_THB} THB / TP={EMERGENCY_TP_THB} THB, let it work."
            )
        elif is_hard or is_final:
            forced_action = "SELL (close position)" if has_position else "BUY"
            lines.append(
                f"⚠️  HARD EMERGENCY: {remaining:.0f} min left, still need {shortage} trade(s). "
                f"MUST {forced_action} NOW (trade_amount_thb={MIN_TRADE_AMOUNT_THB}). "
                f"System will apply tight SL={EMERGENCY_SL_THB} THB / TP={EMERGENCY_TP_THB} THB. Override score/spread."
            )
        else:
            forced_action = "SELL (close position)" if has_position else "BUY"
            lines.append(
                f"⚠️  SOFT EMERGENCY: {remaining:.0f} min left, still need {shortage} trade(s). "
                f"MUST {forced_action} NOW if signal is reasonable (trade_amount_thb={MIN_TRADE_AMOUNT_THB}). "
                "Override spread rules. Quota compliance required."
            )
    elif session["phase"] == "quota":
        lines.append(
            "QuotaFill : Agent รันทุก 30 นาที — ใช้ 5m data ใน prompt เพื่อดู momentum ล่าสุด แต่ไม่ใช่ scalping จริง"
        )
        lines.append(
            "           ตัดสินใจบน 30m candle เป็นหลัก | ใช้ 5m RSI/BB เป็น entry timing context เท่านั้น"
        )
        lines.append(
            "           For quota-forced trades: as soon as any profit appears, "
            "move SL to breakeven immediately (Breakeven Trailing)."
        )

    if position_age_min >= TIME_EXIT_MINUTES:
        lines.append(
            f"⏱️  TIME-EXIT: Open position held {position_age_min:.0f} min (≥ {TIME_EXIT_MINUTES} min limit). "
            "If TP not reached and loss < 1×ATR, CLOSE position now to free capital and count toward quota."
        )

    style_hints = {
        "Momentum & Divergence": "Follow lingering XAU trend vs DXY. Scalp RSI divergence against DXY for reversal.",
        "Thai Gold Arbitrage & Range": "Before 09:00 play BB range (sideways). After 09:00: USD/THB weak → BUY bias even if XAU flat.",
        "Trend Breakout": "MACD zero-line cross = breakout signal. Enter on first pullback in trend direction.",
        "News-Driven Intelligence": "Max weight to news sentiment (Flash model output). Use ATR to size SL for volatility regime.",
        "Survival & Micro-Trading": "XAU momentum absent (weekend). Rely on Friday close sentiment. Minimum size. Preserve capital.",
    }
    hint = style_hints.get(session["style"], "")
    if hint:
        lines.append(f"Strategy  : {hint}")

    return "\n".join(lines)


# ==========================================
# 6. MASTER PROMPT ASSEMBLY
# ==========================================
MIN_TRADE_AMOUNT_THB = int(os.getenv("MIN_TRADE_AMOUNT_THB", "1000"))
CASH_BUFFER_THB = int(os.getenv("CASH_BUFFER_THB", "0"))
MAX_DAILY_LOSS_THB = int(os.getenv("MAX_DAILY_LOSS_THB", "150"))
MAX_SESSION_LOSS_THB = int(os.getenv("MAX_SESSION_LOSS_THB", "50"))


def create_master_prompt(
    tech_state,
    macro_state,
    news_state,
    history_state="",
    portfolio_state="",
    session_state="",
    htf_state="",
    regime="UNKNOWN",
    htf_bias="NEUTRAL",
    time_exit_hint: str = "",
):
    # Pre-compute ก่อน f-string หลัก — Python 3.11 ไม่อนุญาต f"""...""" ซ้อนใน f"""..."""
    _time_exit_section = (
        "\n[TIME-EXIT ALERT (จาก TP/SL monitor)]\n"
        + time_exit_hint + "\n"
        + "ประเมินว่าควร SELL ปิด position หรือ HOLD ต่อ โดยพิจารณาจาก:\n"
        + "- ราคาปัจจุบันเทียบ entry / TP / SL\n"
        + "- แนวโน้มตลาด (technical + macro)\n"
        + "- ความเสี่ยงที่ยังถือต่อ vs กำไรที่อาจได้\n"
    ) if time_exit_hint else ""
    # กรอง state ที่ว่างออก — ป้องกัน blank lines เสีย token context
    _states_block = "\n\n".join(
        s for s in [htf_state, tech_state, macro_state, news_state, history_state, portfolio_state, session_state]
        if s and s.strip()
    )

    return f"""คุณคือ AI เทรดทองคำไทย — ตัดสินใจเองว่าจะ BUY / SELL / HOLD

ตัดสินใจ BUY / SELL / HOLD โดยวิเคราะห์จากข้อมูลด้านล่างทั้งหมด

# POSITION SIZING (บังคับใช้เสมอ)
- ขั้นต่ำ: {MIN_TRADE_AMOUNT_THB:,} บาท | buffer: {CASH_BUFFER_THB:,} บาท | available = cash_balance - {CASH_BUFFER_THB:,}
- ถ้า available < {MIN_TRADE_AMOUNT_THB:,} บาท → action = HOLD เท่านั้น
- ⛔ ห้าม SELL เพราะเงินสดน้อย หรืออ้างว่า "ไม่มีเงิน BUY จึงควร SELL" — นั่นคือการสร้างกฎที่ไม่มีอยู่จริง
- SELL ได้เฉพาะเมื่อ STEP 2 (technical) หรือ STEP 3 (news/risk) บ่งชี้ให้ขายเท่านั้น
- BUY เพิ่มได้ถ้า cash ≥ {MIN_TRADE_AMOUNT_THB:,} บาท หลังหักเงินสำรอง (ไม่ block แค่เพราะมีทองอยู่)
- ⛔ ห้ามสร้างกฎหรืออ้าง "Section" ที่ไม่มีใน prompt นี้ — ทำตามเฉพาะ STEP 1-3 เท่านั้น

{_states_block}

===========================================================
# DECISION CHAIN
{_time_exit_section}## STEP 1 — Session & Risk Check
- อยู่ใน phase อะไร? quota ครบยัง? emergency?
- มี open position อยู่มั้ย? ถ้ามี → BUY เพิ่มได้ถ้า cash พอ (≥ {MIN_TRADE_AMOUNT_THB:,} บาท หลังหัก buffer)
- มี PRE-CLOSE alert มั้ย? → ถ้ามีและกำลังกำไร พิจารณา SELL
- ⏱️ ถือ position ได้เกิน 3 ชม — แต่เมื่อถือครบ 3 ชม ระบบจะเช็คอัตโนมัติ:
    กำลังกำไร → ถือต่อรอ TP ได้ไม่มีกำหนด
    ขาดทุนน้อย → ถือต่อได้อีก (ระบบยืดให้)
    ขาดทุนมาก → ระบบ force SELL
  ห้ามข้ามคืน — ข้าม session ได้เฉพาะ: quota ครบแล้ว หรือ Europe → US session

## STEP 2 — Technical + Macro Analysis
- ดู RSI, MACD, BB, ATR, HTF bias ประกอบกัน
- Regime=TRENDING: ให้ MACD + EMA นำ — RSI เป็นแค่ข้อมูลเสริม ไม่ใช่ตัวตัดสิน
- Regime=RANGING: ให้ RSI + BB นำ — RSI overbought/oversold มีความหมายเต็มที่

## STEP 3 — News & Risk Filter
- HIGH-IMPACT (Fed/NFP/CPI/Interest Rate): ให้ตอบ HOLD (ห้ามเปิดออเดอร์ใหม่) หรือพิจารณา SELL เพื่อลดความเสี่ยงหากถือ position อยู่
- MEDIUM (Inflation/PMI/Retail Sales/ISM): ประเมินผลกระทบต่อทองก่อน ถ้าเสี่ยงสูง → HOLD
- Spread > 1.5×AvgSpread → slippage เสี่ยง → พิจารณา HOLD
- Fibonacci resistance ใกล้ราคา ±0.15% → ระวัง BUY

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ค่าต่อไปนี้ระบบคำนวณและ override อัตโนมัติ — ใส่ 0 เสมอ ไม่ต้องคิดเอง:
- stop_loss_price: ระบบตั้ง SL ห่างจากราคาซื้อ {MIN_SL_DISTANCE_THB} บาท (net ขาดทุน ~{MIN_SL_DISTANCE_THB - 100} บาทหลังหัก spread)
- take_profit_price: ระบบตั้ง TP ห่างจากราคาซื้อ {MIN_TP_DISTANCE_THB} บาท (net กำไร ~{MIN_TP_DISTANCE_THB - 100} บาทหลังหัก spread)
- trade_amount_thb: ระบบกำหนดให้ (BUY=ขั้นต่ำ, SELL=ปิดทั้งหมด, HOLD=0)

Return ONLY valid JSON. Do NOT wrap the output in ```json tags. No markdown, no explanation outside JSON:
{{"reasoning":"[S1 session/risk] [S2 technical analysis] [S3 news filter]","action":"BUY"|"SELL"|"HOLD","trade_amount_thb":0,"stop_loss_price":0,"take_profit_price":0,"confidence_score":<0.1-1.0>}}""".strip()


# ==========================================
# 7. VALIDATOR & SHORT-TERM MEMORY
# ==========================================
class LLMValidationError(Exception):
    pass


def _derive_signal_score(
    row,
    macro: dict = None,
    news_score: int = 0,
    htf_bias: str = "NEUTRAL",
    session_name: str = "Europe",
) -> int:
    """
    คำนวณ score จาก indicator + macro + news โดยปรับน้ำหนักตาม session และ HTF bias

    Session profiles (rsi_wt / mom_wt / macro_wt):
      Asia   : RSI weight สูง (mean-revert), momentum weight ต่ำ (ตลาดนิ่ง)
      Europe : สมดุล
      US     : RSI weight 0 (ห้ามสวนเทรนด์!), momentum weight สูง (ตลาด trending)
      Sat/Sun: เหมือน Asia

    HTF bias multiplier (คูณ score สุดท้าย):
      BULLISH → ×1.2  |  NEUTRAL → ×1.0  |  BEARISH → ×0.8
    """
    _SESSION_PROFILES = {
        "Asia":     {"rsi_wt": 1.5, "mom_wt": 0.6, "macro_wt": 1.0},
        "Europe":   {"rsi_wt": 1.0, "mom_wt": 1.0, "macro_wt": 1.0},
        "US":       {"rsi_wt": 0.0, "mom_wt": 1.8, "macro_wt": 1.2},
        "Saturday": {"rsi_wt": 1.5, "mom_wt": 0.6, "macro_wt": 0.5},
        "Sunday":   {"rsi_wt": 1.5, "mom_wt": 0.6, "macro_wt": 0.5},
    }
    p = _SESSION_PROFILES.get(session_name, {"rsi_wt": 1.0, "mom_wt": 1.0, "macro_wt": 1.0})

    score = 0.0
    _ema_trend_up = float(row["EMA_14"]) > float(row["EMA_30"])
    _regime = _detect_market_regime(row)

    # --- Momentum (EMA + MACD) × mom_wt ---
    mom_score = 0.0
    mom_score += 2.0 if _ema_trend_up else -2.0
    mom_score += 2.0 if float(row["MACD_Histogram"]) > 0 else -2.0
    score += mom_score * p["mom_wt"]

    # --- RSI mean-reversion × rsi_wt ---
    # US session: rsi_wt=0 → RSI ไม่มีผลเลย ป้องกันสวนเทรนด์
    rsi = float(row["RSI"])
    rsi_score = 0.0
    if rsi > 70:
        if _regime == "TRENDING" and _ema_trend_up:
            rsi_score = -1.0  # RSI>70 ใน TRENDING = ห้าม BUY ใหม่ (รอ pullback)
        elif _ema_trend_up:
            rsi_score = -1.0  # momentum แรงแต่ไม่ใช่ TRENDING
        else:
            rsi_score = -3.0  # overbought จริง EMA ลง
    elif rsi < 30:
        if htf_bias == "BEARISH" or not _ema_trend_up:
            rsi_score = 1.0   # oversold แต่ยังขาลง ระวัง
        else:
            rsi_score = 3.0   # oversold + uptrend = bounce แรง
    elif rsi > 60:
        rsi_score = -1.0
    elif rsi < 40:
        rsi_score = 1.0
    _rsi_contrib = rsi_score * p["rsi_wt"]
    score += _rsi_contrib

    # --- Bollinger Band (regime-aware) — ไม่คูณ weight เป็น price-level signal ---
    bb_upper = float(row.get("BB_Upper") or 0)
    bb_lower = float(row.get("BB_Lower") or 0)
    price = float(row.get("Close") or 0)
    _bb_contrib = 0.0
    if bb_upper > 0 and bb_lower > 0 and price > 0:
        if _regime == "TRENDING":
            if price <= bb_lower:
                _bb_contrib = 1.0   # support bounce ใน trend
            elif price >= bb_upper:
                _bb_contrib = -1.5  # ห้าม BUY ใหม่เหนือ BB_Upper — รอกลับเข้า band
        else:  # RANGING
            if price <= bb_lower:
                _bb_contrib = 2.0
            elif price >= bb_upper:
                _bb_contrib = -2.0
    # Cap combined RSI+BB ≤ -4.0 ใน RANGING — ป้องกัน event เดียว (RSI OB + BB Upper) ทำ score ติดลบเกิน
    if _regime == "RANGING" and _rsi_contrib + _bb_contrib < -4.0:
        _bb_contrib = -4.0 - _rsi_contrib
    score += _bb_contrib

    # --- Macro × macro_wt ---
    macro_score = 0.0
    if macro:
        roc_dxy = macro.get("ROC_DXY")
        if isinstance(roc_dxy, (int, float)):
            macro_score += 0.5 if roc_dxy < 0 else -0.5  # DXY ลด → ทองขึ้น (ลด weight ครึ่ง — correlate สูงกับ USDTHB)

        roc_usdthb = macro.get("ROC_USD_THB")
        if isinstance(roc_usdthb, (int, float)):
            macro_score += 0.5 if roc_usdthb > 0 else -0.5  # USD/THB สูง → ทองไทยแพง (ลด weight ครึ่ง)

        vix = macro.get("VIX")
        if isinstance(vix, (int, float)):
            if vix > 20:
                macro_score += 1.0   # risk-off → demand ทอง
            elif vix < 15:
                macro_score -= 1.0   # risk-on → ลด safe-haven
    score += macro_score * p["macro_wt"]

    # --- News — clamp ±2 (ลดจาก ±3 เพราะ compound กับ VIX ทำให้ bearish bias สูงเกิน) ---
    if news_score != 0:
        score += max(-2.0, min(2.0, float(news_score)))

    # --- HTF Bias Multiplier ---
    _htf_mult = {"BULLISH": 1.2, "NEUTRAL": 1.0, "BEARISH": 0.8}
    score *= _htf_mult.get(htf_bias, 1.0)

    return round(score, 2)




def validate_llm_decision(
    decision: dict,
    row,
    current_price: float,
    macro: dict = None,
    cash_balance: float = 0.0,
    gold_price: dict = None,  # dict จาก fetch_current_gold_price() สำหรับ spread check
    is_emergency: bool = False,  # True = bypass spread limit (end-of-session emergency)
    total_gold: float = 0.0,  # น้ำหนักทองที่ถืออยู่ — ใช้ enforce position stacking rule
    avg_cost: float = 0.0,  # ราคาทุนเฉลี่ยของ position — ใช้ check double BUY loss
) -> dict:
    errors, warnings = [], []

    # Schema validation
    required = {
        "action": str,
        "trade_amount_thb": (int, float),
        "stop_loss_price": (int, float),
        "take_profit_price": (int, float),
        "confidence_score": (int, float),
        "reasoning": str,
    }
    for field, typ in required.items():
        if field not in decision:
            errors.append(f"Missing field: '{field}'")
            continue
        if not isinstance(decision[field], typ):
            try:
                decision[field] = float(decision[field])
            except:
                errors.append(f"'{field}' type error: {decision[field]!r}")
    if errors:
        raise LLMValidationError("Schema: " + ", ".join(errors))

    action = str(decision["action"]).upper()
    decision["action"] = action
    # Override trade_amount_thb ทุก action — LLM ไม่ต้องรู้ขนาด position
    if action == "BUY":
        decision["trade_amount_thb"] = MIN_TRADE_AMOUNT_THB
    elif action == "SELL":
        _bid_price = (gold_price.get("buy") or 0) if gold_price else 0  # BID = เงินที่ user ได้รับจริง
        _sell_basis = _bid_price if _bid_price > 0 else avg_cost
        decision["trade_amount_thb"] = round(total_gold * _sell_basis) if total_gold > 0 and _sell_basis > 0 else MIN_TRADE_AMOUNT_THB
        decision["_sell_gold_weight"] = total_gold  # น้ำหนักทองจริงจาก transactions (บาทน้ำหนัก)
    elif action == "HOLD":
        decision["trade_amount_thb"] = 0
    trade_amt = float(decision["trade_amount_thb"])
    sl = float(decision["stop_loss_price"])
    tp = float(decision["take_profit_price"])
    conf = float(decision["confidence_score"])
    atr = float(row["ATR_14"])

    # Action validity
    if action not in ("BUY", "SELL", "HOLD"):
        errors.append(f"action ต้องเป็น BUY/SELL/HOLD ได้รับ: '{action}'")

    # ฮั่วเซ่งเฮง spread limit check (ยกเว้น emergency mode)
    if gold_price and action in ("BUY", "SELL"):
        spread_ok, spread_thb = check_spread_limit(gold_price)
        if not spread_ok:
            if is_emergency:
                warnings.append(
                    f"Spread กว้าง ({spread_thb:.0f} บาท > {SPREAD_LIMIT_THB} บาท) "
                    "แต่อยู่ใน EMERGENCY mode — ยืนยันเทรดต่อ"
                )
            else:
                errors.append(
                    f"Spread ฮั่วเซ่งเฮง กว้างผิดปกติ ({spread_thb:.0f} บาท > {SPREAD_LIMIT_THB} บาท) "
                    "— ระงับการเทรดชั่วคราว"
                )

    # บล็อก SELL เมื่อไม่มี position
    if action == "SELL" and total_gold <= 0:
        errors.append("ห้าม SELL: ไม่มีทองที่ถืออยู่ (total_gold = 0) — บังคับ HOLD")

    # Position stacking check — อนุญาต BUY เพิ่มได้ถ้าผ่านทุกเงื่อนไข
    if action == "BUY" and total_gold > 0:
        # Hard cap: max 2 BUY stacked (ป้องกัน martingale / catching a falling knife)
        _current_position_value = total_gold * current_price if current_price > 0 else 0
        if _current_position_value >= 2 * MIN_TRADE_AMOUNT_THB:
            errors.append(
                f"ห้าม BUY เพิ่ม: position value ({_current_position_value:,.0f} บาท) ≥ "
                f"2×MIN ({2 * MIN_TRADE_AMOUNT_THB:,} บาท) — max 2 stack เท่านั้น"
            )
        _available_for_stack = max(0.0, cash_balance - CASH_BUFFER_THB)
        if _available_for_stack < MIN_TRADE_AMOUNT_THB:
            errors.append(
                f"ห้าม BUY เพิ่ม: มีทองอยู่แล้ว {total_gold:.4f} บาทน้ำหนัก "
                f"และ cash ไม่พอ (available={_available_for_stack:,.0f} < {MIN_TRADE_AMOUNT_THB:,} บาท)"
            )
        if conf < 0.8:
            errors.append(
                f"ห้าม double BUY: confidence {conf:.0%} < 80% — ต้อง sure กว่านี้ก่อน average up"
            )
        if avg_cost > 0 and current_price < avg_cost:
            _loss_thb = avg_cost - current_price
            _loss_pct = _loss_thb / avg_cost * 100
            if _loss_pct > 0.3:
                errors.append(
                    f"ห้าม double BUY: position ขาดทุน {_loss_thb:,.0f} THB ({_loss_pct:.2f}%) "
                    f"จาก avg_cost {avg_cost:,.0f} — ห้าม average down"
                )

    # TRENDING safety net — block เฉพาะ exhaustion ชัดเจน (RSI extreme + MACD ยืนยัน)
    if action == "BUY":
        _val_regime = _detect_market_regime(row)
        _val_rsi = float(row.get("RSI", 0) or 0)
        _val_macd_hist = float(row.get("MACD_Histogram", 0) or 0)
        if _val_regime == "TRENDING" and _val_rsi > 75 and _val_macd_hist < 0:
            errors.append(
                f"ห้าม BUY: RSI={_val_rsi:.1f} > 75 และ MACD_Histogram={_val_macd_hist:.4f} < 0 — momentum หมดแล้ว"
            )

    # trade_amount_thb validation
    _available_cash = max(0.0, cash_balance - CASH_BUFFER_THB)
    if action == "BUY":
        if trade_amt < MIN_TRADE_AMOUNT_THB:
            errors.append(
                f"trade_amount_thb ({trade_amt:,.0f}) ต่ำกว่าขั้นต่ำ ({MIN_TRADE_AMOUNT_THB:,} บาท)"
            )
        if trade_amt > _available_cash:
            errors.append(
                f"trade_amount_thb ({trade_amt:,.0f}) เกินเงินที่ใช้ได้ ({_available_cash:,.0f} บาท หลังหัก buffer)"
            )
        max_by_conf = _available_cash * (0.8 if conf >= 0.8 else 0.6 if conf >= 0.6 else 0.4)
        if trade_amt > max_by_conf + 100:  # +100 รองรับการปัดเศษ
            warnings.append(
                f"trade_amount_thb ({trade_amt:,.0f}) สูงกว่าที่ confidence {conf:.0%} อนุญาต ({max_by_conf:,.0f} บาท)"
            )
    elif action == "HOLD":
        decision["stop_loss_price"] = 0
        decision["take_profit_price"] = 0

    # SL/TP validation — ข้ามทั้งหมด เพราะระบบ compute_sl_tp() override ค่า BUY อยู่แล้ว
    # LLM ส่ง 0 มาเสมอ (ตาม prompt) → ไม่ validate ค่า 0
    if action == "SELL":
        decision["stop_loss_price"] = 0
        decision["take_profit_price"] = 0
        sl, tp = 0.0, 0.0

    # ATR bounds + Stop Loss % ของ trade amount
    # หมายเหตุ: ตรวจเป็น warning เท่านั้น เพราะ run_agent() จะ override SL/TP ด้วย ATR-based อยู่แล้ว
    if atr > 0 and action == "BUY":
        sl_d = abs(current_price - sl)
        tp_d = abs(tp - current_price)
        if sl_d < atr * 0.3:
            warnings.append(
                f"SL ใกล้เกินไป: {sl_d:.2f} < 0.3×ATR ({atr * 0.3:.2f}) — จะถูก override ด้วย ATR"
            )
        if sl_d > atr * 8:
            warnings.append(
                f"SL ไกลผิดปกติ: {sl_d:.2f} > 8×ATR ({atr * 8:.2f}) — อาจ high volatility"
            )
        if tp_d > atr * 20:
            warnings.append(
                f"TP กว้างมาก: {tp_d:.2f} > 20×ATR ({atr * 20:.2f}) — ตรวจสอบความสมเหตุสมผล"
            )
        if sl_d > 0 and tp_d < sl_d:
            warnings.append(f"R:R ต่ำกว่า 1:1 ({tp_d / sl_d:.2f}) — TP < SL distance")

    # Stop Loss % ของ trade amount — BUY เท่านั้น (SELL ไม่มี SL จริง = sl ถูก clear เป็น 0 แล้ว)
    if action == "BUY" and trade_amt > 0 and current_price > 0 and sl > 0:
        sl_pct_of_trade = (abs(current_price - sl) / current_price) * trade_amt
        max_sl_loss_thb = trade_amt * 0.05
        if sl_pct_of_trade > max_sl_loss_thb:
            warnings.append(
                f"SL (LLM) ทำให้ขาดทุนได้ถึง {sl_pct_of_trade:,.0f} บาท "
                f"เกิน 5% ของ trade amount ({max_sl_loss_thb:,.0f} บาท) — จะถูก override"
            )

    # Confidence range
    if not (0.1 <= conf <= 1.0):
        errors.append(f"confidence_score {conf} ต้องอยู่ใน [0.1, 1.0]")

    # Reasoning length
    if len(str(decision.get("reasoning", "")).strip()) < 20:
        errors.append("reasoning สั้นเกินไป — น่าจะเป็น placeholder")

    # XAU/USD intraday spread warning (wide candle)
    spread = float(row.get("Spread", 0) or 0)
    avg_spread = float(row.get("Avg_Spread", 0) or 0)
    if avg_spread > 0 and spread > avg_spread * 1.5 and action != "HOLD":
        warnings.append(
            f"Wide spread ({spread:.2f} > 1.5×{avg_spread:.2f}) — slippage สูง"
        )

    # Fibonacci resistance/support warning
    fibo_50 = float(row.get("Fibo_50", 0) or 0)
    fibo_618 = float(row.get("Fibo_61_8", 0) or 0)
    if action == "BUY" and fibo_50 > 0:
        if abs(current_price - fibo_50) / fibo_50 < 0.0015:
            warnings.append(f"ราคาอยู่ใกล้ Fibonacci 50% resistance ({fibo_50:.2f})")
    if action == "SELL" and fibo_618 > 0:
        if abs(current_price - fibo_618) / fibo_618 < 0.0015:
            warnings.append(f"ราคาอยู่ใกล้ Fibonacci 61.8% support ({fibo_618:.2f})")

    if errors:
        raise LLMValidationError(
            f"Validation ล้มเหลว {len(errors)} ข้อ: " + " | ".join(errors)
        )
    if warnings:
        decision["_warnings"] = warnings
        for w in warnings:
            print(f"[VALIDATOR WARN] {w}")

    print(
        f"[VALIDATOR] PASSED — action={action}, amount={trade_amt:,.0f}฿, conf={conf:.0%}, SL={sl:.2f}, TP={tp:.2f}"
    )
    return decision


def fetch_transaction_pnl(days: int = 3) -> str:
    """คืน string สรุป realized P&L จาก transactions ล่าสุด สำหรับแนบใน history prompt
    ช่วยให้ LLM รู้ว่า trade ที่ผ่านมา WIN หรือ LOSS จริง (ไม่ใช่แค่ signal)
    """
    cutoff = (now_thai() - timedelta(days=days)).isoformat()
    conn = None
    rows = []
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT type, gold_weight, price_per_unit, timestamp FROM transactions "
                    "WHERE timestamp >= %s ORDER BY id ASC",
                    (cutoff,),
                )
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT type, gold_weight, price_per_unit, timestamp FROM transactions "
                    "WHERE timestamp >= ? ORDER BY id ASC",
                    (cutoff,),
                ).fetchall()
            ]
    except Exception as e:
        print(f"[WARN] fetch_transaction_pnl: {e}")
    finally:
        if conn:
            conn.close()

    if not rows:
        return ""

    # จับคู่ BUY→SELL แบบ FIFO เพื่อคำนวณ realized P&L
    buy_stack = []  # [{"weight": float, "price": float, "ts": str}]
    realized = []  # [{"buy_ts", "sell_ts", "weight", "buy_price", "sell_price", "pnl"}]

    for t in rows:
        wt = float(t["gold_weight"])
        px = float(t["price_per_unit"])
        ts = str(t["timestamp"])[:16]
        if t["type"] == "BUY":
            buy_stack.append({"weight": wt, "price": px, "ts": ts})
        elif t["type"] == "SELL" and buy_stack:
            remaining = wt
            for buy in buy_stack[:]:
                if remaining <= 0:
                    break
                matched = min(buy["weight"], remaining)
                pnl = matched * (px - buy["price"])
                realized.append(
                    {
                        "buy_ts": buy["ts"],
                        "sell_ts": ts,
                        "buy_price": buy["price"],
                        "sell_price": px,
                        "pnl": pnl,
                    }
                )
                remaining -= matched
                buy["weight"] -= matched
                if buy["weight"] < 1e-9:
                    buy_stack.remove(buy)

    if not realized:
        return ""

    lines = ["# 4b. REALIZED P&L (actual trade outcomes)"]
    total_pnl = 0.0
    for r in realized[-5:]:  # แสดงสูงสุด 5 รายการล่าสุด
        outcome = "WIN" if r["pnl"] >= 0 else "LOSS"
        lines.append(
            f"  {r['buy_ts']} BUY@{r['buy_price']:,.0f} → "
            f"{r['sell_ts']} SELL@{r['sell_price']:,.0f} | "
            f"P&L: {r['pnl']:+,.0f} บาท [{outcome}]"
        )
        total_pnl += r["pnl"]
    lines.append(f"  Total realized ({days}d): {total_pnl:+,.0f} บาท")
    return "\n".join(lines)


def fetch_recent_trades(days: int = 3) -> list:
    cutoff = (now_thai() - timedelta(days=days)).isoformat()
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT timestamp, action, trade_amount_thb, stop_loss_price, take_profit_price, "
                    "confidence_score, reasoning FROM trades WHERE timestamp >= %s ORDER BY id DESC",
                    (cutoff,),
                )
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT timestamp, action, trade_amount_thb, stop_loss_price, take_profit_price, "
                    "confidence_score, reasoning FROM trades WHERE timestamp >= ? ORDER BY id DESC",
                    (cutoff,),
                ).fetchall()
            ]
    except Exception as e:
        print(f"[WARN] fetch_recent_trades: {e}")
        rows = []
    finally:
        if conn:
            conn.close()
    return rows


def generate_history_state(trades: list) -> str:
    if not trades:
        return "# 4. HISTORICAL CONTEXT\nNo recent trades in the last 3 days."
    lines = ["# 4. HISTORICAL CONTEXT (last 3 days — avoid repeating failed reasoning)"]
    lines.append("| # | Timestamp | Action | Amount(฿) | SL | TP | Conf | Reasoning |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for i, t in enumerate(trades[:10], 1):
        rsn = str(t.get("reasoning") or "")
        rsn = (rsn[:37] + "...") if len(rsn) > 40 else rsn
        lines.append(
            f"| {i} | {str(t.get('timestamp', ''))[:16]} | {t.get('action', '?')} "
            f"| {float(t.get('trade_amount_thb') or 0):,.0f} "
            f"| {t.get('stop_loss_price') or 0:.2f} | {t.get('take_profit_price') or 0:.2f} "
            f"| {float(t.get('confidence_score') or 0):.0%} | {rsn} |"
        )
    return "\n".join(lines)


# ==========================================
# 8b. PORTFOLIO STATUS
# ==========================================
def fetch_portfolio() -> dict:
    """คำนวณ portfolio ปัจจุบันจาก transactions (Weighted Average Cost)
    ใช้ connection เดียวสำหรับทั้ง transactions และ cash_balance เพื่อป้องกัน resource leak
    """
    conn = None
    rows = []
    cash_balance = 0.0
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT type, gold_weight, price_per_unit FROM transactions ORDER BY id ASC"
                )
                rows = [dict(r) for r in cur.fetchall()]
                cur.execute("SELECT cash_balance FROM portfolio_config WHERE id=1")
                cfg = cur.fetchone()
                if cfg:
                    cash_balance = float(cfg["cash_balance"] or 0)
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT type, gold_weight, price_per_unit FROM transactions ORDER BY id ASC"
                ).fetchall()
            ]
            cfg = conn.execute(
                "SELECT cash_balance FROM portfolio_config WHERE id=1"
            ).fetchone()
            if cfg:
                cash_balance = float(cfg["cash_balance"] or 0)
    except Exception as e:
        print(f"[WARN] fetch_portfolio: {e}")
    finally:
        if conn:
            conn.close()

    total_gold = 0.0
    total_cost = 0.0

    for t in rows:
        weight = float(t["gold_weight"])
        price = float(t["price_per_unit"])
        if t["type"] == "BUY":
            total_cost += weight * price
            total_gold += weight
        elif t["type"] == "SELL" and total_gold > 0:
            # clamp weight ไม่ให้เกิน gold ที่มีอยู่จริง (ป้องกัน WAC ติดลบ)
            weight = min(weight, total_gold)
            avg = total_cost / total_gold
            total_cost -= weight * avg
            total_gold -= weight

    # safety clamp — รวม floating-point near-zero และ rounding mismatch ระหว่าง BUY/SELL weight
    if total_gold < 1e-6 or total_cost < 0:
        total_gold = 0.0
        total_cost = 0.0

    avg_cost = (total_cost / total_gold) if total_gold > 0 else 0.0

    return {
        "total_gold": total_gold,  # full float precision — ป้องกัน rounding ทำให้ gram คลาดเคลื่อน
        "avg_cost": round(avg_cost, 2),
        "total_cost": round(total_cost, 2),
        "cash_balance": round(cash_balance, 2),
    }


def save_cash_balance(amount: float):
    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO portfolio_config (id, cash_balance) VALUES (1, {ph})"
                    f" ON CONFLICT (id) DO UPDATE SET cash_balance=EXCLUDED.cash_balance",
                    (amount,),
                )
        else:
            conn.execute(
                f"INSERT OR REPLACE INTO portfolio_config (id, cash_balance) VALUES (1, {ph})",
                (amount,),
            )
        conn.commit()
    except Exception as e:
        print(f"[ERROR] save_cash_balance failed: {e}")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn:
            conn.close()


def generate_portfolio_state(
    portfolio: dict,
    current_gold_thb: float = None,
    daily_pnl: float = 0.0,
    session_pnl: float = 0.0,
) -> str:
    total_gold = portfolio.get("total_gold", 0)
    avg_cost = portfolio.get("avg_cost", 0)
    cash_balance = portfolio.get("cash_balance", 0)

    lines = [
        "# 5. PORTFOLIO STATUS",
        "| Field | Value |",
        "|---|---|",
        f"| เงินสดในพอร์ต | {cash_balance:,.2f} บาท |",
    ]

    if total_gold > 0:
        lines.append(f"| ทองที่ถืออยู่ | {total_gold:.4f} บาทน้ำหนัก |")
        lines.append(f"| ราคาทุนเฉลี่ย | {avg_cost:,.0f} บาท/บาทน้ำหนัก |")
        if current_gold_thb and avg_cost > 0:
            current_value = total_gold * current_gold_thb
            cost_value = total_gold * avg_cost
            pnl = current_value - cost_value
            pnl_pct = (pnl / cost_value) * 100
            lines.append(
                f"| ราคาปัจจุบัน (Gold Now) | {current_gold_thb:,.0f} บาท/บาทน้ำหนัก |"
            )
            lines.append(f"| กำไร/ขาดทุน | {pnl:+,.0f} บาท ({pnl_pct:+.1f}%) |")
    else:
        lines.append("| ทองที่ถืออยู่ | ไม่มี |")

    lines.append(f"| กำไร/ขาดทุน session นี้ (realized) | {session_pnl:+,.0f} บาท |")
    lines.append(f"| กำไร/ขาดทุนสะสมวันนี้ (realized) | {daily_pnl:+,.0f} บาท |")

    available = max(0.0, cash_balance - CASH_BUFFER_THB)
    available_floor = int(available)  # floor ป้องกัน LLM ส่ง trade_amount เกิน cash จริง
    lines.append(f"| เงินสำรอง (buffer ห้ามใช้) | {CASH_BUFFER_THB:,} บาท |")
    lines.append(f"| เงินที่ใช้ได้จริง | {available_floor:,} บาท |")
    if available_floor < MIN_TRADE_AMOUNT_THB:
        if total_gold > 0:
            lines.append("| สถานะ | เงินไม่พอ BUY — แต่สามารถ SELL ปิด position ได้ |")
        else:
            lines.append("| สถานะ | เงินไม่พอซื้อ และไม่มีทอง — ต้องเป็น HOLD เท่านั้น |")
    else:
        lines.append(f"| ซื้อขั้นต่ำต่อครั้ง | {MIN_TRADE_AMOUNT_THB:,} บาท |")
        if current_gold_thb and current_gold_thb > 0:
            can_buy = available_floor / current_gold_thb
            lines.append(f"| ซื้อทองได้สูงสุด (จากเงินที่ใช้ได้) | {can_buy:.4f} บาทน้ำหนัก |")

    lines.append("")
    _sizing_note = (
        f"(BUY ขั้นต่ำ {MIN_TRADE_AMOUNT_THB:,} บาท — ถ้าเงินไม่พอ BUY แต่มีทองอยู่ ให้ SELL ปิด position แทน HOLD)"
        if total_gold > 0
        else f"(ซื้อขั้นต่ำ {MIN_TRADE_AMOUNT_THB:,} บาท — ถ้าเงินไม่พอให้ trade_amount_thb=0 และ action=HOLD)"
    )
    lines.append(
        "ใช้ข้อมูล portfolio นี้คำนวณ trade_amount_thb ใน JSON response: "
        "พิจารณาจากเงินที่ใช้ได้จริง, confidence_score, position ปัจจุบัน และ P/L "
        + _sizing_note
    )
    return "\n".join(lines)


# ==========================================
# 8. LLM CALL — Gemini (with retry)
# ==========================================
def call_llm(prompt: str, model: str = None, thinking_level: str = None) -> dict:
    from google.genai import types

    model = model or GEMINI_TRADING_MODEL

    # เลือก thinking_level ตาม model: Pro → ใช้ค่าที่ส่งมา หรือ default จาก env
    # Flash fallback → ใช้ GEMINI_FALLBACK_THINKING_LEVEL (low/minimal)
    if thinking_level is None:
        is_fallback = model == GEMINI_FALLBACK_MODEL
        thinking_level = (
            GEMINI_FALLBACK_THINKING_LEVEL if is_fallback else GEMINI_THINKING_LEVEL
        )

    print(
        f"[LLM] Model: {model} | thinking_level: {thinking_level} | Prompt: ~{len(prompt) // 4} tokens"
    )

    _gen_config = types.GenerateContentConfig(
        temperature=0,
        thinking_config=types.ThinkingConfig(thinking_budget=1024),
        http_options=types.HttpOptions(timeout=120000),
    )

    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=_gen_config,
    )

    raw = response.text
    if not raw:
        finish = getattr(response, "candidates", [{}])
        reason = (
            finish[0].get("finish_reason", "UNKNOWN") if finish else "NO_CANDIDATES"
        )
        raise ValueError(f"LLM returned empty response (finish_reason={reason})")
    raw = raw.strip()
    print(f"[LLM] Raw response:\n{raw}\n")
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if match:
        raw = match.group(1).strip()
    return json.loads(raw)


def call_llm_with_retry(
    prompt: str,
    row,
    current_price: float,
    macro: dict = None,
    cash_balance: float = 0.0,
    gold_price: dict = None,
    is_emergency: bool = False,
    total_gold: float = 0.0,
    avg_cost: float = 0.0,
) -> dict:
    """ยิง Gemini พร้อม exponential backoff และ fallback model
    Phase 1: Pro → Pro → Flash (LLM_MAX_RETRIES ครั้ง)
    Phase 2: ถ้าเจอ 503/504 → Flash × 3 เพิ่มเติม
    """
    last_error = None
    use_fallback = False
    got_503 = False

    def _try_call(model_name: str) -> dict:
        decision = call_llm(prompt, model=model_name)
        return validate_llm_decision(
            decision,
            row,
            current_price,
            macro,
            cash_balance,
            gold_price=gold_price,
            is_emergency=is_emergency,
            total_gold=total_gold,
            avg_cost=avg_cost,
        )

    # --- Phase 1: Pro → Pro → Flash ---
    for attempt in range(1, LLM_MAX_RETRIES + 1):
        use_model = GEMINI_FALLBACK_MODEL if use_fallback else GEMINI_TRADING_MODEL

        if attempt > 1:
            wait_sec = 60 if use_fallback else 30
            print(f"[LLM] Waiting {wait_sec}s before attempt {attempt}...")
            time.sleep(wait_sec)

        try:
            print(
                f"[LLM] Phase1 attempt {attempt}/{LLM_MAX_RETRIES} — model: {use_model}"
            )
            result = _try_call(use_model)
            print(f"[LLM] Success on Phase1 attempt {attempt} (model: {use_model})")
            return result
        except (LLMValidationError, json.JSONDecodeError, ValueError) as e:
            last_error = e
            print(f"[LLM] Phase1 attempt {attempt} failed (validation): {e}")
        except Exception as e:
            msg_lower = str(e).lower()
            # Error ถาวร — ไม่ retry
            if any(
                k in msg_lower
                for k in (
                    "api key",
                    "invalid key",
                    "permission denied",
                    "quota exceeded",
                    "billing",
                )
            ):
                raise RuntimeError(f"LLM permanent error (ไม่ retry): {e}")
            # 503/504 → สลับ Flash ทันที
            if (
                "503" in str(e)
                or "504" in str(e)
                or "unavailable" in msg_lower
                or "high demand" in msg_lower
            ):
                got_503 = True
                if not use_fallback:
                    print(
                        f"[LLM] 503/504 detected — switching to Flash model immediately"
                    )
                    use_fallback = True
            last_error = e
            print(f"[LLM] Phase1 attempt {attempt} failed: {e}")

    # --- Phase 2: Flash × 3 (เฉพาะเมื่อเจอ 503/504 ใน Phase 1) ---
    if got_503:
        print(f"[LLM] Phase2: 503/504 fallback — trying {GEMINI_FALLBACK_MODEL} × 3")
        for attempt in range(1, 4):
            if attempt > 1:
                print(f"[LLM] Phase2 waiting 30s before attempt {attempt}...")
                time.sleep(30)
            try:
                print(
                    f"[LLM] Phase2 attempt {attempt}/3 — model: {GEMINI_FALLBACK_MODEL}"
                )
                result = _try_call(GEMINI_FALLBACK_MODEL)
                print(f"[LLM] Success on Phase2 attempt {attempt}")
                return result
            except (LLMValidationError, json.JSONDecodeError, ValueError) as e:
                last_error = e
                print(f"[LLM] Phase2 attempt {attempt} failed (validation): {e}")
            except Exception as e:
                last_error = e
                print(f"[LLM] Phase2 attempt {attempt} failed: {e}")

    # ล้มเหลวทุก attempt → return HOLD พร้อมเหตุผล แทนที่จะ raise error
    reason = str(last_error) if last_error else "LLM ล้มเหลวทุก attempt"
    print(f"[LLM] All attempts failed — forcing HOLD: {reason}")
    return {
        "action": "HOLD",
        "trade_amount_thb": 0,
        "stop_loss_price": 0,
        "take_profit_price": 0,
        "confidence_score": 0,
        "reasoning": f"LLM ล้มเหลว — บังคับ HOLD เหตุผล: {reason}",
    }


# ==========================================
# 9. TRADE LOGGER
# ==========================================
def load_history():
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM trades ORDER BY id DESC")
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM trades ORDER BY id DESC"
                ).fetchall()
            ]
        return {"trades": rows}
    except Exception as e:
        print(f"[WARN] load_history: {e}")
        return {"trades": []}
    finally:
        if conn:
            conn.close()


def send_trade_log(decision: dict) -> dict | None:
    """
    ส่ง signal ไปยัง Trade Log API กลางตาม student guide
    required fields:
    - action: BUY / SELL / HOLD
    - price: ใช้ MARKET หากไม่มี execution price เฉพาะรายการ
    - reason: ใช้ reasoning ของระบบ ห้ามว่าง
    """
    if not TRADE_LOG_ENABLED:
        return None
    if not TRADE_LOG_API_KEY:
        print("[WARN] Skip Trade Log API — missing TRADE_LOG_API_KEY")
        return None

    action = str(decision.get("action", "")).upper().strip()
    if action not in ("BUY", "SELL", "HOLD"):
        raise ValueError(f"Trade Log API: invalid action '{action}'")

    reason = str(decision.get("reasoning") or decision.get("reason") or "").strip()
    if not reason:
        raise ValueError("Trade Log API: reason is required")

    raw_price = decision.get("log_price", decision.get("price", "MARKET"))
    if isinstance(raw_price, str):
        raw_price = raw_price.strip()
    if raw_price in ("", None):
        raw_price = "MARKET"

    payload = {
        "action": action,
        "price": raw_price,
        "reason": reason,
        "signal_source": "gold_agent",
        "confidence": float(decision.get("confidence_score", 0) or 0),
        "trade_amount_thb": float(decision.get("trade_amount_thb", 0) or 0),
        "stop_loss_price": float(decision.get("stop_loss_price", 0) or 0),
        "take_profit_price": float(decision.get("take_profit_price", 0) or 0),
        "logged_at_local": now_thai().isoformat(),
    }

    response = requests.post(
        f"{TRADE_LOG_BASE_URL}/logs",
        headers={
            "Authorization": f"Bearer {TRADE_LOG_API_KEY}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=TRADE_LOG_TIMEOUT_SEC,
    )
    response.raise_for_status()
    data = response.json()
    remote = data.get("data", {}) if isinstance(data, dict) else {}
    print(
        "[LOG API] Signal sent"
        + (f" id={remote.get('id')}" if remote.get("id") else "")
        + (
            f" created_at={remote.get('created_at')}"
            if remote.get("created_at")
            else ""
        )
    )
    return data


def save_trade(decision: dict):
    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    sql = f"""
        INSERT INTO trades
            (timestamp, action, trade_amount_thb, stop_loss_price, take_profit_price,
             confidence_score, reasoning)
        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
    """
    params = (
        now_thai().isoformat(),
        decision.get("action"),
        decision.get("trade_amount_thb", 0),
        decision.get("stop_loss_price"),
        decision.get("take_profit_price"),
        decision.get("confidence_score"),
        decision.get("reasoning"),
    )
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)
        conn.commit()
        print("[LOG] Signal saved")
        try:
            send_trade_log(decision)
        except Exception as log_err:
            print(f"[WARN] Trade Log API failed (signal ยังบันทึกใน DB แล้ว): {log_err}")
    except Exception as e:
        print(f"[ERROR] save_trade failed — signal NOT saved: {e}")
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn:
            conn.close()


def execute_trade(decision: dict, gold_price: dict, portfolio: dict = None) -> bool:
    """
    บันทึกการซื้อขายจริงลงตาราง transactions และตัด/เพิ่มเงินสดใน portfolio_config
    เรียกหลัง save_trade() เมื่อ action = BUY หรือ SELL เท่านั้น

    ราคาอ้างอิงฮั่วเซ่งเฮง:
    - BUY  : ซื้อทองจากร้าน → จ่ายที่ราคา sell (ราคาที่ร้านขายออก = ราคาสูงกว่า)
    - SELL : ขายทองให้ร้าน  → รับที่ราคา buy  (ราคาที่ร้านรับซื้อ  = ราคาต่ำกว่า)
    คืน True ถ้าสำเร็จ
    """
    action = str(decision.get("action", "")).upper()
    trade_amt = float(decision.get("trade_amount_thb", 0) or 0)

    if action not in ("BUY", "SELL") or trade_amt <= 0:
        return False
    if not gold_price:
        print("[EXEC] ไม่มีราคาทองไทย — ข้าม execute_trade()")
        return False

    price_sell = float(gold_price.get("sell", 0))  # ราคาที่ร้านขายออก (คุณซื้อ)
    price_buy = float(gold_price.get("buy", 0))  # ราคาที่ร้านรับซื้อ (คุณขาย)

    if action == "BUY":
        if price_sell <= 0:
            print("[EXEC] ราคา sell ไม่ถูกต้อง — ข้าม")
            return False
        gold_weight = round(trade_amt / price_sell, 6)
        price_unit = price_sell
        cash_delta = -trade_amt  # เงินออก
        note = f"BUY {gold_weight:.4f} บาทน้ำหนัก @ {price_sell:,.0f} THB"

    else:  # SELL
        if price_buy <= 0:
            print("[EXEC] ราคา buy ไม่ถูกต้อง — ข้าม")
            return False
        # ขายทองทั้งหมดที่ถืออยู่ — ไม่คำนวณย้อนกลับจาก THB เพื่อป้องกัน rounding error
        if portfolio is None:
            portfolio = fetch_portfolio()
        gold_owned = portfolio.get("total_gold", 0)
        gold_weight = gold_owned  # ขาย exactly เท่าที่ซื้อมา
        if gold_weight <= 0:
            print("[EXEC] ไม่มีทองในพอร์ตที่จะขาย — ข้าม")
            return False
        actual_revenue = round(gold_weight * price_buy, 2)
        cash_delta = actual_revenue  # เงินเข้า
        price_unit = price_buy
        note = f"SELL {gold_weight:.6f} บาทน้ำหนัก @ {price_buy:,.0f} THB (revenue {actual_revenue:,.0f} บาท)"

    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    try:
        conn = _get_db()
        # 1. บันทึก transaction
        tx_sql = (
            f"INSERT INTO transactions (timestamp, type, gold_weight, price_per_unit, note)"
            f" VALUES ({ph},{ph},{ph},{ph},{ph})"
        )
        tx_params = (now_thai().isoformat(), action, gold_weight, price_unit, note)

        # 2. อัปเดต cash_balance
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(tx_sql, tx_params)
                cur.execute(
                    f"UPDATE portfolio_config SET cash_balance = cash_balance + {ph} WHERE id = 1",
                    (cash_delta,),
                )
        else:
            conn.execute(tx_sql, tx_params)
            conn.execute(
                f"UPDATE portfolio_config SET cash_balance = cash_balance + {ph} WHERE id = 1",
                (cash_delta,),
            )
        conn.commit()
        print(f"[EXEC] ✅ {note} | cash_delta = {cash_delta:+,.0f} บาท")
        return True

    except Exception as e:
        print(f"[EXEC] ❌ execute_trade failed: {e}")
        return False
    finally:
        if conn:
            conn.close()


def _tg_escape(text: str) -> str:
    """Escape HTML special characters for Telegram HTML parse mode."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ==========================================
# TP/SL REAL-TIME MONITOR
# ==========================================
_tp_sl_alert_sent: dict = {}  # { "TP" | "SL": timestamp ที่ส่งล่าสุด }
_pre_close_fired_ts: float = 0.0  # timestamp ที่ยิง PRE-CLOSE ล่าสุด (cooldown 2 นาที)
_emergency_fired_session: str = ""  # quota_group+date ที่ยิง emergency run_agent() แล้ว
_emergency_last_fire_time: datetime = None  # เวลาที่ยิง emergency ครั้งล่าสุด
_sl_cooldown_until: datetime = None  # ห้าม BUY จนถึงเวลานี้ (set เมื่อ SL โดน)
_consec_sl_count: int = 0  # จำนวน SL ติดกันใน session ปัจจุบัน (Item 6)
_consec_sl_session: str = None  # quota_group ที่นับ SL อยู่
_win_rate_alerted_date: str = (
    ""  # วันที่ส่ง win rate alert ล่าสุด (YYYY-MM-DD) — ส่งได้วันละ 1 ครั้ง ตี 2
)
EMERGENCY_REFIRE_MINUTES = int(
    os.getenv("EMERGENCY_REFIRE_MINUTES", "10")
)  # ยิงซ้ำได้ทุก N นาทีถ้า quota ยังไม่ครบ


def _fetch_xauusd_price() -> float:
    """ดึงราคา XAU/USD ปัจจุบัน — 1 API call (Twelve Data /price endpoint)"""
    resp = requests.get(
        "https://api.twelvedata.com/price",
        params={"symbol": "XAU/USD", "apikey": _td_get_key()},
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    if "price" not in data:
        raise ValueError(f"Twelve Data price error: {data}")
    return float(data["price"])


def _update_buy_sl(new_sl: float) -> None:
    """อัพเดท stop_loss_price ของ BUY signal ล่าสุดใน trades table (ใช้โดย trailing stop)"""
    conn = None
    ph = "%s" if _DB_IS_POSTGRES else "?"
    try:
        conn = _get_db()
        q = (
            f"UPDATE trades SET stop_loss_price = {ph}"
            f" WHERE id = (SELECT id FROM trades WHERE action='BUY' ORDER BY id DESC LIMIT 1)"
        )
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(q, (new_sl,))
        else:
            conn.execute(q, (new_sl,))
        conn.commit()
        print(f"[TRAILING] Updated last BUY SL → {new_sl:.2f}")
    except Exception as e:
        print(f"[TRAILING] _update_buy_sl failed: {e}")
    finally:
        if conn:
            conn.close()


def _has_pending_sell_after_buy() -> bool:
    """ตรวจว่ามี SELL signal ใน trades หลังจาก BUY ล่าสุดแล้วหรือยัง (ป้องกัน duplicate SELL)"""
    conn = None
    try:
        conn = _get_db()
        q = (
            "SELECT"
            " (SELECT MAX(id) FROM trades WHERE action='BUY') AS last_buy_id,"
            " (SELECT MAX(id) FROM trades WHERE action='SELL') AS last_sell_id"
        )
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(q)
                r = cur.fetchone()
                last_buy, last_sell = (r[0] or 0), (r[1] or 0)
        else:
            r = conn.execute(q).fetchone()
            last_buy, last_sell = (r["last_buy_id"] or 0), (r["last_sell_id"] or 0)
        return last_sell > last_buy
    except Exception as e:
        print(f"[TP/SL] _has_pending_sell_after_buy failed: {e}")
        return False
    finally:
        if conn:
            conn.close()


def fetch_last_buy_signal() -> dict | None:
    """ดึง BUY signal ล่าสุดเพียง 1 record — เร็วกว่า fetch_recent_trades(7) แล้ว filter"""
    conn = None
    try:
        conn = _get_db()
        q = "SELECT * FROM trades WHERE action='BUY' ORDER BY id DESC LIMIT 1"
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(q)
                row = cur.fetchone()
                return dict(row) if row else None
        else:
            row = conn.execute(q).fetchone()
            return dict(row) if row else None
    except Exception as e:
        print(f"[TP/SL] fetch_last_buy_signal failed: {e}")
        return None
    finally:
        if conn:
            conn.close()


def _has_recent_sell_signal(minutes: int = 30) -> bool:
    """คืน True ถ้ามี SELL signal ใน trades table ภายใน X นาทีที่ผ่านมา (ป้องกัน duplicate จาก run_agent + check_tp_sl)"""
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM trades WHERE action='SELL' AND timestamp >= NOW() - INTERVAL '%s minutes' LIMIT 1",
                    (minutes,),
                )
                return cur.fetchone() is not None
        else:
            cutoff = (now_thai() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
            row = conn.execute(
                "SELECT 1 FROM trades WHERE action='SELL' AND timestamp >= ? LIMIT 1", (cutoff,)
            ).fetchone()
            return row is not None
    except Exception as e:
        print(f"[TP/SL] _has_recent_sell_signal failed: {e}")
        return False
    finally:
        if conn:
            conn.close()


def _save_mini_sell(reason: str, price: float, sl: float, tp: float, total_gold: float = 0.0) -> bool:
    """บันทึก SELL signal จาก mini-check (TP/SL hit) ลง trades table — คืน True ถ้า save สำเร็จ"""
    trade_amount = round(total_gold * price) if total_gold > 0 and price > 0 else 0
    decision = {
        "action": "SELL",
        "price": price,
        "trade_amount_thb": trade_amount,
        "stop_loss_price": sl,
        "take_profit_price": tp,
        "confidence_score": 0.9,
        "reasoning": reason,
    }
    try:
        save_trade(decision)
        print(f"[TP/SL] SELL signal saved: {reason}")
        return True
    except Exception as e:
        print(f"[TP/SL] save_trade failed: {e}")
        return False


def check_tp_sl_alert() -> None:
    """
    Mini-check ทุก 5 นาที: ดึงราคาทองไทย ฮั่วเซ่งเฮง (buy price) 1 call
    - ถ้า TP hit → save SELL signal + Telegram alert
    - ถ้า SL hit → save SELL signal + Telegram alert
    - ถ้าราคาถึง Trailing trigger → Telegram alert ให้ย้าย SL
    - ถ้า Emergency + ขาด quota + ยังไม่เคยยิง → trigger run_agent() ทันที
    spam guard: แต่ละ event ส่งซ้ำได้ทุก 30 นาที
    """
    global \
        _emergency_fired_session, \
        _emergency_last_fire_time, \
        _consec_sl_count, \
        _consec_sl_session, \
        _win_rate_alerted_date

    # 0. Win Rate daily alert — ส่งตี 2 วันละ 1 ครั้ง (ตลาดปิด มีเวลาทบทวนก่อน Asia 06:00)
    _now_wr = now_thai()
    if (
        _now_wr.hour == 2 and _now_wr.weekday() != 6
    ):  # ตี 2 ยกเว้นอาทิตย์ (จ 00:00-05:59 ปิด)
        _today_str = _now_wr.strftime("%Y-%m-%d")
        if _win_rate_alerted_date != _today_str:
            _win_rate = get_recent_win_rate(10)
            if _win_rate is not None and _win_rate < 0.4:
                print(f"[WIN RATE] {_win_rate:.0%} < 40% — ส่ง daily alert ตี 2")
                try:
                    _tg_send(
                        f"⚠️ <b>Win Rate ต่ำกว่าเกณฑ์</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"📉 Win Rate 10 trades ล่าสุด: <b>{_win_rate:.0%}</b> (ต่ำกว่า 40%)\n"
                        f"📝 ควรทบทวนกลยุทธ์การเทรดก่อนตลาดเปิด 06:00 น.\n"
                        f"⏰ {_now_wr.strftime('%Y-%m-%d %H:%M:%S')}"
                    )
                except Exception:
                    pass
            _win_rate_alerted_date = _today_str  # mark วันนี้แล้วไม่ว่า win rate จะต่ำหรือไม่

    # 1. Emergency check — ยิง run_agent() ทุก EMERGENCY_REFIRE_MINUTES นาทีจนกว่า quota จะครบ
    session_now = get_current_session()
    if session_now and session_now["is_emergency"]:
        quota_group = session_now["quota_group"]
        date_str = now_thai().strftime("%Y-%m-%d")
        fire_key = f"{quota_group}_{date_str}"
        trade_count = get_session_trade_count(
            session_now["quota_start"], session_now["quota_end"]
        )
        if trade_count < QUOTA_MIN_TRADES:
            now_t = now_thai()
            # ยิงซ้ำได้ทุก EMERGENCY_REFIRE_MINUTES นาที (หรือถ้ายังไม่เคยยิง session นี้)
            can_refire = (
                _emergency_fired_session != fire_key
                or _emergency_last_fire_time is None
                or (now_t - _emergency_last_fire_time).total_seconds()
                >= EMERGENCY_REFIRE_MINUTES * 60
            )
            if can_refire:
                _emergency_fired_session = fire_key
                _emergency_last_fire_time = now_t
                print(
                    f"[EMERGENCY] {quota_group} เหลือ {session_now['remaining_min']:.0f} นาที quota {trade_count}/{QUOTA_MIN_TRADES} — trigger run_agent()"
                )
                try:
                    run_agent(wait_lock_sec=90)  # รอ lock สูงสุด 90 วินาทีแทน skip ทันที
                except Exception as e:
                    print(f"[EMERGENCY] run_agent() failed: {e}")
                return  # run_agent() จัดการ TP/SL ด้วยตัวเองแล้ว

    # 1. ตรวจว่ามี open position ไหม
    try:
        portfolio = fetch_portfolio()
    except Exception as e:
        print(f"[TP/SL] fetch_portfolio failed: {e}")
        return
    if portfolio.get("total_gold", 0) <= 1e-6:
        return  # ไม่มีทองในพอร์ต
    # ป้องกัน duplicate: ถ้ามี SELL signal ภายใน 30 นาที (จาก run_agent หรือ check_tp_sl ก่อนหน้า) → ข้าม
    if _has_recent_sell_signal(30):
        print("[TP/SL] มี SELL signal ล่าสุดภายใน 30 นาที — ข้ามเพื่อป้องกัน duplicate")
        return
    # entry จริง (avg_cost) — แม่นกว่า (sl+tp)/2 และรองรับ double BUY
    _entry_price = portfolio.get("avg_cost", 0.0)

    # 2. หา TP/SL จาก BUY signal ล่าสุด
    last_buy = fetch_last_buy_signal()
    if not last_buy:
        return
    tp = float(last_buy.get("take_profit_price") or 0)
    sl = float(last_buy.get("stop_loss_price") or 0)
    if tp <= 0 or sl <= 0:
        return

    # Guard: ถ้า TP/SL < 10,000 แสดงว่าเป็นค่าเก่าหน่วย XAU/USD (ก่อน migration เป็น THB)
    # ราคาทองไทยต่ำสุดไม่ควรต่ำกว่า 10,000 THB/บาทน้ำหนัก จึงข้ามการเช็คเพื่อป้องกัน false trigger
    _MIN_THB = 10_000
    if tp < _MIN_THB or sl < _MIN_THB:
        print(
            f"[TP/SL] SL={sl:.2f} TP={tp:.2f} ดูเหมือนค่าเก่าหน่วย USD — ข้ามการเช็ค (ต้องรอ BUY ใหม่ที่คำนวณเป็น THB)"
        )
        return

    # 3. ดึงราคาทองไทย ฮั่วเซ่งเฮง (ใช้ราคาไทยแทน XAU/USD เพื่อให้ตรงกับราคาที่ user ซื้อขายจริง)
    try:
        _gold_thb = fetch_current_gold_price()
        price = _gold_thb["buy"]  # ราคาที่ร้านรับซื้อ — user ขายได้จริงที่ราคานี้
    except Exception as e:
        print(f"[TP/SL] ดึงราคาทองไทยล้มเหลว: {e}")
        return

    print(f"[TP/SL] Thai Gold Buy={price:,.2f} THB | TP={tp:,.2f} | SL={sl:,.2f}")

    now_ts = time.time()
    cooldown = 30 * 60

    def _should_alert(key: str) -> bool:
        return now_ts - _tp_sl_alert_sent.get(key, 0) > cooldown

    if price >= tp and _should_alert("TP"):
        _tp_sl_alert_sent["TP"] = now_ts
        # Item 6: TP hit → reset consecutive SL counter
        _consec_sl_count = 0
        _consec_sl_session = None
        reason = f"TP HIT: ราคาทองไทย {price:,.2f} ≥ TP {tp:,.2f} THB — mini-check auto SELL signal"
        _saved = _save_mini_sell(reason, price, sl, tp, portfolio.get("total_gold", 0.0))
        if _saved:
            try:
                _tg_send(
                    f"🎯 <b>TP HIT — SELL Signal สร้างแล้ว</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
                    f"🎯 TP: <b>{tp:,.2f} THB</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"✅ ระบบสร้าง <b>SELL signal</b> แล้ว\n"
                    f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                    f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                print("[TP/SL] ✅ TP hit — SELL signal saved + alert sent")
            except Exception as e:
                print(f"[TP/SL] Telegram failed: {e}")
        return  # TP hit แล้ว — ไม่ต้องตรวจ TIME_EXIT ซ้อน

    elif price <= sl and _should_alert("SL"):
        global _sl_cooldown_until
        _tp_sl_alert_sent["SL"] = now_ts
        _sl_cooldown_until = now_thai() + timedelta(minutes=SL_COOLDOWN_MINUTES)
        # Item 6: นับ consecutive SL ใน session เดียวกัน
        _cur_session_for_sl = get_current_session()
        _cur_group = _cur_session_for_sl["quota_group"] if _cur_session_for_sl else None
        if _cur_group and _cur_group == _consec_sl_session:
            _consec_sl_count += 1
        else:
            _consec_sl_count = 1
            _consec_sl_session = _cur_group
        print(f"[CONSEC SL] count={_consec_sl_count} session={_consec_sl_session}")
        reason = f"SL HIT: ราคาทองไทย {price:,.2f} ≤ SL {sl:,.2f} THB — mini-check auto SELL signal"
        _saved = _save_mini_sell(reason, price, sl, tp, portfolio.get("total_gold", 0.0))
        print(
            f"[SL COOLDOWN] ห้าม BUY ใหม่จนถึง {_sl_cooldown_until.strftime('%H:%M')} ({SL_COOLDOWN_MINUTES} นาที)"
        )
        if _saved:
            try:
                _tg_send(
                    f"🛑 <b>SL HIT — SELL Signal สร้างแล้ว</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
                    f"🛑 SL: <b>{sl:,.2f} THB</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚠️ ระบบสร้าง <b>SELL signal</b> แล้ว\n"
                    f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                    f"⏳ Cooldown: ห้าม BUY ใหม่ {SL_COOLDOWN_MINUTES} นาที (ถึง {_sl_cooldown_until.strftime('%H:%M')})\n"
                    f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                print("[TP/SL] 🛑 SL hit — SELL signal saved + alert sent")
            except Exception as e:
                print(f"[TP/SL] Telegram failed: {e}")
        return  # SL hit แล้ว — ไม่ต้องตรวจ TIME_EXIT ซ้อน

    # 4a. 75% SL warning — แจ้งเตือนให้พิจารณา SELL ก่อนถึง SL จริง (ยังไม่ auto SELL)
    _sl_dist = (_entry_price - sl) if (_entry_price > 0 and sl > 0 and _entry_price > sl) else 0
    _warn75 = sl + _sl_dist * 0.25  # ราคาที่ผ่านมาแล้ว 75% ของระยะ SL
    if (
        _sl_dist > 0
        and price <= _warn75
        and price > sl  # ยังไม่ถึง SL จริง
        and _should_alert("SL_75")
    ):
        _tp_sl_alert_sent["SL_75"] = now_ts
        _pct_to_sl = (_entry_price - price) / _sl_dist * 100
        reason = (
            f"SL 75% WARNING: ราคา {price:,.2f} ผ่านมาแล้ว {_pct_to_sl:.0f}% ของ SL distance "
            f"(entry={_entry_price:,.2f} SL={sl:,.2f}) — auto SELL signal"
        )
        _saved = _save_mini_sell(reason, price, sl, tp, portfolio.get("total_gold", 0.0))
        if _saved:
            try:
                _tg_send(
                    f"⚠️ <b>ใกล้ SL 75% — SELL Signal สร้างแล้ว</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
                    f"📍 Entry (avg_cost): <b>{_entry_price:,.2f} THB</b>\n"
                    f"🔴 SL: <b>{sl:,.2f} THB</b>\n"
                    f"📉 ผ่านมาแล้ว <b>{_pct_to_sl:.0f}%</b> ของ SL distance\n"
                    f"⚠️ เหลืออีก <b>{price - sl:,.2f} THB</b> ถึง SL\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"✅ ระบบสร้าง <b>SELL signal</b> แล้ว\n"
                    f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                    f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                print(f"[TP/SL] ⚠️ SL 75% — SELL signal saved + alert sent ({_pct_to_sl:.0f}% ถึง SL)")
            except Exception as e:
                print(f"[TP/SL] Telegram failed: {e}")

    # 4b. Emergency Breakeven — ขาย ณ breakeven/กำไรนิดหน่อย ถ้า session ใกล้จบและราคาถึงทุน
    _session_be = get_current_session()
    _loss_thb = _entry_price - price  # บวก = ขาดทุน (BID < ASK ที่ซื้อมา)
    if (
        _session_be
        and _session_be.get("remaining_min", 9999) <= EMERGENCY_MINUTES
        and _entry_price > 0
        and _loss_thb <= EMERG_BE_MAX_LOSS_THB  # ยอมขาดทุนได้ ≤ 100 บาท (ครอบคลุม spread)
        and price < tp                           # ป้องกัน double trigger กับ TP block ด้านบน
        and _should_alert("EMERG_BE")
    ):
        _tp_sl_alert_sent["EMERG_BE"] = now_ts
        _net_thb = round(price - _entry_price, 2)
        _be_reason = (
            f"EMERGENCY BREAKEVEN: session เหลือ {_session_be['remaining_min']:.0f} นาที | "
            f"ราคา {price:,.2f} vs avg_cost {_entry_price:,.2f} (net {_net_thb:+,.0f} THB/บาทน้ำหนัก) — ขาย ณ breakeven/ขาดทุน ≤ {EMERG_BE_MAX_LOSS_THB}"
        )
        _saved = _save_mini_sell(_be_reason, price, sl, tp, portfolio.get("total_gold", 0.0))
        _net_label = f"+{_net_thb:,.0f}" if _net_thb >= 0 else f"{_net_thb:,.0f}"
        if _saved:
            try:
                _tg_send(
                    f"💚 <b>EMERGENCY BREAKEVEN — SELL Signal สร้างแล้ว</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⏱️ Session เหลือ: <b>{_session_be['remaining_min']:.0f} นาที</b>\n"
                    f"💰 ราคาปัจจุบัน: <b>{price:,.2f} THB</b>\n"
                    f"💵 ราคาทุน (avg_cost): <b>{_entry_price:,.2f} THB</b>\n"
                    f"{'✅' if _net_thb >= 0 else '⚠️'} net: <b>{_net_label} THB/บาทน้ำหนัก</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"⚠️ ระบบสร้าง <b>SELL signal</b> แล้ว (ตัด position ก่อน session ปิด)\n"
                    f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                    f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                print(
                    f"[TP/SL] 💚 EMERGENCY BREAKEVEN — price={price:,.2f} avg_cost={_entry_price:,.2f} "
                    f"net={_net_thb:+,.0f} THB/บาทน้ำหนัก (loss_thb={_loss_thb:.0f} ≤ {EMERG_BE_MAX_LOSS_THB}) — SELL signal saved"
                )
            except Exception as e:
                print(f"[TP/SL] Telegram failed: {e}")
        return  # Emergency Breakeven สร้าง SELL แล้ว — ไม่ต้องตรวจ TIME_EXIT ซ้อน

    # 5. TIME_EXIT — ถ้า position อายุ ≥ TIME_EXIT_MINUTES ให้ LLM ประเมิน (หรือ force SELL ถ้า SL ใกล้มาก)
    _position_age_te = get_open_position_age()
    if _position_age_te >= TIME_EXIT_MINUTES and _should_alert("TIME_EXIT"):
        _entry_est_te = _entry_price if _entry_price > 0 else (sl + tp) / 2
        _sl_dist_te = _entry_est_te - sl
        _sl_prox_pct = (
            (_entry_est_te - price) / _sl_dist_te * 100 if _sl_dist_te > 0 else 0.0
        )
        _tp_dist_te = tp - _entry_est_te
        _tp_prox_pct = (
            (price - _entry_est_te) / _tp_dist_te * 100 if _tp_dist_te > 0 and price > _entry_est_te else 0.0
        )
        _tp_sl_alert_sent["TIME_EXIT"] = now_ts
        print(
            f"[TIME-EXIT] age={_position_age_te:.0f}m SL_prox={_sl_prox_pct:.0f}% TP_prox={_tp_prox_pct:.0f}%"
        )
        if _sl_prox_pct >= 75:
            # ใกล้ SL มาก → force SELL ทันที ไม่รอ LLM
            _te_reason = (
                f"TIME-EXIT force SELL: ถือ {_position_age_te:.0f} นาที (≥ {TIME_EXIT_MINUTES} นาที) "
                f"+ SL proximity {_sl_prox_pct:.0f}% ≥ 75% — ความเสี่ยงสูงเกินไป"
            )
            _saved = _save_mini_sell(_te_reason, price, sl, tp, portfolio.get("total_gold", 0.0))
            if _saved:
                try:
                    _tg_send(
                        f"⏱️ <b>TIME-EXIT — Force SELL</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"⏱️ ถือ position: <b>{_position_age_te:.0f} นาที</b> (≥ {TIME_EXIT_MINUTES} นาที)\n"
                        f"🚨 SL Proximity: <b>{_sl_prox_pct:.0f}%</b> ≥ 75% — ความเสี่ยงสูง\n"
                        f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
                        f"🛑 SL: <b>{sl:,.2f} THB</b> | 🎯 TP: <b>{tp:,.2f} THB</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"⚠️ ระบบสร้าง <b>SELL signal</b> แล้ว\n"
                        f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                        f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                    )
                    print(f"[TIME-EXIT] 🚨 Force SELL — SL proximity {_sl_prox_pct:.0f}%")
                except Exception as e:
                    print(f"[TP/SL] Telegram failed: {e}")
            return  # Force SELL แล้ว — ไม่ต้องตรวจ Emergency ซ้อน
        else:
            # ให้ LLM ประเมิน SELL หรือ HOLD
            _hint = (
                f"ถือ position มา {_position_age_te:.0f} นาที (≥ {TIME_EXIT_MINUTES} นาที) | "
                f"SL proximity {_sl_prox_pct:.0f}% | TP proximity {_tp_prox_pct:.0f}% | "
                f"ราคา {price:,.2f} THB | SL {sl:,.2f} | TP {tp:,.2f}"
            )
            print("[TIME-EXIT] → trigger run_agent() for LLM evaluation")
            try:
                run_agent(time_exit_hint=_hint)
            except Exception as e:
                print(f"[TIME-EXIT] run_agent() failed: {e}")
            return  # run_agent() จัดการต่อแล้ว

    # 6. Emergency TIME_EXIT — force-sell ก่อนจบ session เพื่อนับ quota
    position_age_mini = get_open_position_age()
    session_now = get_current_session()
    is_emergency_exit = session_now and session_now.get("is_emergency", False)
    if is_emergency_exit:
        _quota_check = get_session_trade_count(
            session_now["quota_start"], session_now["quota_end"]
        )
        _quota_met = _quota_check >= QUOTA_MIN_TRADES
        if _quota_met:
            effective_time_exit = max(20.0, session_now["remaining_min"] - 2)
        else:
            effective_time_exit = max(2.0, session_now["remaining_min"] - 2)
        if position_age_mini >= effective_time_exit and _should_alert("TIME_EXIT_EMERGENCY"):
            entry_est = _entry_price if _entry_price > 0 else (sl + tp) / 2
            is_profit = price > entry_est
            _quota_now = get_session_trade_count(
                session_now["quota_start"], session_now["quota_end"]
            )
            _quota_need = _quota_now < QUOTA_MIN_TRADES
            _sell_reason_th = (
                f"ขาด quota ({_quota_now}/{QUOTA_MIN_TRADES}) + session เหลือ {session_now['remaining_min']:.0f} นาที"
                if _quota_need
                else f"session เหลือ {session_now['remaining_min']:.0f} นาที (quota ครบแล้ว {_quota_now}/{QUOTA_MIN_TRADES})"
            )
            _tp_sl_alert_sent["TIME_EXIT_EMERGENCY"] = now_ts
            reason = (
                f"TIME-EXIT Emergency (mini-check): ถือ position {position_age_mini:.0f} นาที — "
                f"SELL เพื่อปิด position ก่อนจบ session ({_sell_reason_th})"
            )
            _saved = _save_mini_sell(reason, price, sl, tp, portfolio.get("total_gold", 0.0))
            if _saved:
                try:
                    _tg_send(
                        f"⏱️ <b>TIME-EXIT (Emergency) — SELL Signal สร้างแล้ว</b>\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"⏱️ ถือ position: <b>{position_age_mini:.0f} นาที</b>\n"
                        f"⚠️ {_sell_reason_th}\n"
                        f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
                        f"{'📈 กำลังกำไร' if is_profit else '📉 ขาดทุน/เท่าทุน'} (entry est. {entry_est:,.2f})\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"⚠️ ระบบสร้าง <b>SELL signal</b> แล้ว\n"
                        f"📝 กรุณาบันทึก transaction ในหน้า Transaction\n"
                        f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
                    )
                    print(
                        f"[TP/SL] ⏱️ TIME-EXIT Emergency — age={position_age_mini:.0f}m remaining={session_now['remaining_min']:.0f}m quota={_quota_now}/{QUOTA_MIN_TRADES} — SELL signal saved"
                    )
                except Exception as e:
                    print(f"[TP/SL] Telegram failed: {e}")
            return

    # 6. Trailing Stop — ขยับ SL มา breakeven เมื่อกำไรถึง TRAILING_STOP_PCT ของ TP distance
    entry_est = _entry_price if _entry_price > 0 else (sl + tp) / 2
    tp_distance = tp - entry_est
    trigger = entry_est + tp_distance * TRAILING_STOP_PCT
    if price >= trigger and sl < entry_est and _should_alert("TRAIL"):
        _tp_sl_alert_sent["TRAIL"] = now_ts
        _update_buy_sl(entry_est)  # อัพเดท SL ใน DB จริง ไม่ใช่แค่ alert
        msg = (
            f"📈 <b>Trailing Stop — SL อัปเดตเป็น Breakeven แล้ว</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 ราคาทองไทย: <b>{price:,.2f} THB</b>\n"
            f"🎯 Trigger ที่ {TRAILING_STOP_PCT:.0%} ของ TP: <b>{trigger:,.2f} THB</b>\n"
            f"✅ SL อัปเดต: <b>{sl:,.2f}</b> → <b>{entry_est:,.2f} THB</b> (breakeven)\n"
            f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
        )
        try:
            _tg_send(msg)
            print(f"[TP/SL] 📈 Trailing stop — SL updated in DB + alert sent (trigger={trigger:.2f})")
        except Exception as e:
            print(f"[TP/SL] Telegram failed: {e}")


def _tg_send(text: str):
    """ส่งข้อความไปยัง Telegram — ตัด message ถ้าเกิน 4096 chars."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    MAX_LEN = 4096
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 20] + "\n<i>...[truncated]</i>"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    response = requests.post(url, json=payload, timeout=10)
    if response.status_code != 200:
        print(f"[ERROR] Telegram {response.status_code}: {response.text}")
    return response


def send_telegram_notification(decision: dict, gold_price: dict, session: dict = None):
    """Sends a trading signal notification to Telegram."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "[WARN] Telegram skipped — TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set"
        )
        return

    action = decision.get("action", "HOLD").upper()
    trade_amt = decision.get("trade_amount_thb", 0)
    sl = decision.get("stop_loss_price", 0)
    tp = decision.get("take_profit_price", 0)
    confidence = float(decision.get("confidence_score", 0))
    reasoning = _tg_escape(decision.get("reasoning", "No reasoning provided."))

    price_sell = gold_price.get("sell", 0) if gold_price else 0
    price_buy = gold_price.get("buy", 0) if gold_price else 0
    emoji = "🚀" if action == "BUY" else "🔻" if action == "SELL" else "🔔"
    session_name = _tg_escape(session.get("name", "N/A") if session else "N/A")
    phase = (
        "Alpha"
        if session and session.get("phase") == "alpha"
        else "Quota"
        if session
        else "N/A"
    )

    # Amount line: BUY แสดง THB, SELL แสดงกรัมจาก transactions (ตรงกับแอป ออม Now)
    _BAHT_TO_GRAM = 15.244  # 1 บาทน้ำหนัก = 15.244 กรัม
    if action == "SELL":
        _gold_weight_baht = decision.get("_sell_gold_weight", 0)
        if _gold_weight_baht > 0:
            _gold_weight_gram = _gold_weight_baht * _BAHT_TO_GRAM
            amount_line = f"💰 <b>Amount:</b> {_gold_weight_gram:.4f} กรัม (~{trade_amt:,.0f} THB)\n"
        else:
            amount_line = f"💰 <b>Amount:</b> {trade_amt:,.0f} THB\n"
    else:
        amount_line = f"💰 <b>Amount:</b> {trade_amt:,.0f} THB\n"

    message = (
        f"{emoji} <b>GOLD TRADING SIGNAL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Action:</b> {action}\n"
        + amount_line +
        f"🛑 <b>Stop Loss:</b> {sl:,.2f} THB\n"
        f"🎯 <b>Take Profit:</b> {tp:,.2f} THB\n"
        f"📈 <b>Confidence:</b> {confidence:.0%}\n"
        f"⏱ <b>Session:</b> {session_name} ({phase})\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🔔 <b>Gold Price (THB):</b>\n"
        f"  • Buy: {price_buy:,.0f}\n"
        f"  • Sell: {price_sell:,.0f}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 <b>Reasoning:</b>\n"
        f"{reasoning}"
    )

    try:
        _tg_send(message)
        print("[LOG] Telegram notification sent successfully")
    except Exception as e:
        print(f"[ERROR] Telegram notification error: {e}")


def send_telegram_error(error_msg: str):
    """Sends an error notification to Telegram."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "[WARN] Telegram error skipped — TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set"
        )
        return

    message = (
        f"❌ <b>GOLD AGENT ERROR</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ <b>Message:</b>\n"
        f"<code>{_tg_escape(error_msg)}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ {now_thai().strftime('%Y-%m-%d %H:%M:%S')}"
    )

    try:
        _tg_send(message)
        print("[LOG] Telegram error notification sent")
    except Exception as e:
        print(f"[ERROR] Telegram error notification failed: {e}")


# ==========================================
# 9b. HELPER FUNCTIONS (Items 5, 8)
# ==========================================


def _get_upcoming_major_events(within_minutes: int = NEWS_BLACKOUT_MINUTES) -> dict:
    """Item 5: ดึง Finnhub economic calendar เช็คว่ามีข่าวสำคัญใน N นาทีข้างหน้ามั้ย
    HIGH impact (Fed/NFP/CPI/Interest Rate) → blackout 30 นาที ห้ามเทรด
    MEDIUM impact (Inflation/PMI/Retail Sales) → ส่ง LLM ประเมินผลกระทบแทน ไม่ block อัตโนมัติ
    คืน dict {"high": [...], "medium": [...]}
    """
    HIGH_IMPACT = {"fed", "fomc", "cpi", "nfp", "nonfarm", "payroll", "gdp", "pce", "interest rate"}
    MEDIUM_IMPACT = {"inflation", "unemployment", "retail sales", "pmi", "ism", "trade balance"}

    HIGH_BLACKOUT_MIN = 30
    MEDIUM_LOOKAHEAD_MIN = 15

    result = {"high": [], "medium": []}
    try:
        now_t = now_thai()
        from_d = now_t.strftime("%Y-%m-%d")
        to_d = (now_t + timedelta(days=1)).strftime("%Y-%m-%d")
        resp = requests.get(
            "https://finnhub.io/api/v1/calendar/economic",
            params={"from": from_d, "to": to_d, "token": FINNHUB_API_KEY},
            timeout=8,
        )
        if resp.status_code != 200:
            return result
        events = resp.json().get("economicCalendar", [])
        for ev in events:
            ev_time_str = ev.get("time") or ev.get("date")
            if not ev_time_str:
                continue
            try:
                ev_dt = datetime.fromisoformat(ev_time_str.replace("Z", "+00:00"))
                ev_dt_thai = ev_dt.astimezone(_TZ_THAI).replace(tzinfo=None)
            except Exception:
                continue
            name = (ev.get("event") or "").lower()
            ev_label = ev.get("event", "Major Event")
            if any(kw in name for kw in HIGH_IMPACT):
                cutoff = now_t + timedelta(minutes=HIGH_BLACKOUT_MIN)
                if now_t <= ev_dt_thai <= cutoff:
                    result["high"].append(f"{ev_label} [BLACKOUT-30min]")
            elif any(kw in name for kw in MEDIUM_IMPACT):
                cutoff = now_t + timedelta(minutes=MEDIUM_LOOKAHEAD_MIN)
                if now_t <= ev_dt_thai <= cutoff:
                    result["medium"].append(f"{ev_label} [ASSESS]")
        return result
    except Exception as e:
        print(f"[WARN] Economic calendar fetch failed: {e}")
        return result


def get_recent_win_rate(n: int = 10) -> float | None:
    """Item 8: คำนวณ win rate จาก N transactions คู่ BUY-SELL ล่าสุด
    คืน float 0-1 หรือ None ถ้าข้อมูลไม่พอ
    """
    cutoff = (now_thai() - timedelta(days=30)).isoformat()
    conn = None
    try:
        conn = _get_db()
        if _DB_IS_POSTGRES:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT type, gold_weight, price_per_unit FROM transactions "
                    "WHERE timestamp >= %s ORDER BY id ASC",
                    (cutoff,),
                )
                rows = [dict(r) for r in cur.fetchall()]
        else:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT type, gold_weight, price_per_unit FROM transactions "
                    "WHERE timestamp >= ? ORDER BY id ASC",
                    (cutoff,),
                ).fetchall()
            ]
    except Exception as e:
        print(f"[WARN] get_recent_win_rate: {e}")
        return None
    finally:
        if conn:
            conn.close()

    buy_stack, outcomes = [], []
    for r in rows:
        wt, px = float(r["gold_weight"]), float(r["price_per_unit"])
        if r["type"] == "BUY":
            buy_stack.append({"weight": wt, "price": px})
        elif r["type"] == "SELL" and buy_stack:
            remaining = wt
            for buy in buy_stack[:]:
                if remaining <= 0:
                    break
                matched = min(buy["weight"], remaining)
                outcomes.append(px >= buy["price"])
                remaining -= matched
                buy["weight"] -= matched
                if buy["weight"] < 1e-9:
                    buy_stack.remove(buy)

    recent = outcomes[-n:]
    if len(recent) < 5:
        return None
    return sum(recent) / len(recent)


# ==========================================
# 10. MAIN AGENT RUNNER
# ==========================================
def run_agent(time_exit_hint: str = "", alpha_mode: bool = False, wait_lock_sec: float = 0) -> dict:
    """wait_lock_sec > 0 → รอ lock ได้นานสูงสุด N วินาที (ใช้สำหรับ emergency call)"""
    if wait_lock_sec > 0:
        acquired = _agent_lock.acquire(blocking=True, timeout=wait_lock_sec)
    else:
        acquired = _agent_lock.acquire(blocking=False)
    if not acquired:
        print("[run_agent] ⚠️ already running — skip concurrent call")
        return {"action": "HOLD", "trade_amount_thb": 0, "stop_loss_price": 0, "take_profit_price": 0, "confidence_score": 0.0, "reasoning": "run_agent already running"}
    try:
        return _run_agent_impl(time_exit_hint, alpha_mode)
    finally:
        _agent_lock.release()


def _run_agent_impl(time_exit_hint: str = "", alpha_mode: bool = False) -> dict:
    sep = "=" * 55
    now = now_thai()
    print(f"\n{sep}")
    print(f"  GOLD SIGNAL AGENT — {now.strftime('%Y-%m-%d %H:%M:%S')}")
    print(sep)

    # --- Market closed guard ---
    if _is_market_closed(now):
        print("[MARKET] ตลาดทองปิด — HOLD อัตโนมัติ")
        # ถ้ามี open position ค้างอยู่ ส่ง Telegram แจ้ง
        try:
            _pf = fetch_portfolio()
            if _pf.get("total_gold", 0) > 1e-6:
                _tg_send(
                    f"⚠️ <b>ตลาดปิด — มี Open Position ค้างอยู่</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"🥇 ทองที่ถือ: <b>{_pf['total_gold']:.4f} บาทน้ำหนัก</b>\n"
                    f"💰 ราคาทุน: <b>{_pf.get('avg_cost', 0):,.0f} บาท</b>\n"
                    f"⏰ ตลาดเปิดใหม่: <b>06:00 น.</b>\n"
                    f"📅 {now.strftime('%Y-%m-%d %H:%M:%S')}"
                )
        except Exception:
            pass
        return {
            "action": "HOLD",
            "trade_amount_thb": 0,
            "stop_loss_price": 0,
            "take_profit_price": 0,
            "confidence_score": 0.1,
            "reasoning": (
                "นอก session เสาร์/อาทิตย์ (09:30-17:30) — ตลาดปิด"
                if now.weekday() >= 5
                else "ตลาดทองปิด — รอ session ถัดไป (Asia 06:00 หรือ US 18:00)"
            ),
        }

    # --- Portfolio (fetch ครั้งเดียว — reuse ทั้ง late-session guard + SL cooldown guard) ---
    _portfolio_quick = fetch_portfolio()

    # --- Session & Quota check ---
    session = get_current_session(now)
    if session:
        # นับ quota ตาม quota_group ของ session ปัจจุบัน
        trade_count = get_session_trade_count(
            session["quota_start"], session["quota_end"]
        )
        print(
            f"[SESSION] {session['name']} (group: {session['quota_group']}) | {session['phase'].upper()} | "
            f"Quota {trade_count}/{QUOTA_MIN_TRADES} | "
            f"{session['remaining_min']:.0f} min left"
            + (
                " | 🔴 HARD EMERGENCY"
                if session.get("is_hard_emergency")
                else " | ⚠️  SOFT EMERGENCY"
                if session.get("is_soft_emergency")
                else ""
            )
        )
        is_emergency = session["is_emergency"] and (trade_count < QUOTA_MIN_TRADES)
        quota_met = trade_count >= QUOTA_MIN_TRADES

        # --- Late-session guard: quota ครบ + เหลือเวลาน้อย → ไม่เปิด position ใหม่ ---
        # ป้องกันการเปิด BUY ใกล้ปิด session โดยไม่มีเวลาให้ราคาวิ่ง
        _late_no_position = (
            quota_met
            and session["remaining_min"] <= 30
            and not _get_pending_position_from_trades(session["quota_start"])[0]
            and _portfolio_quick.get("total_gold", 0) <= 1e-6
        )
        if _late_no_position:
            print(
                f"[LATE-SESSION] quota ครบ ({trade_count}/{QUOTA_MIN_TRADES}) "
                f"เหลือ {session['remaining_min']:.0f} นาที ไม่มี position — HOLD ไม่เปิดใหม่"
            )
            return {
                "action": "HOLD",
                "trade_amount_thb": 0,
                "stop_loss_price": 0,
                "take_profit_price": 0,
                "confidence_score": 0.1,
                "reasoning": (
                    f"Late-session guard: quota ครบ {trade_count}/{QUOTA_MIN_TRADES} "
                    f"เหลือ {session['remaining_min']:.0f} นาที — ไม่เปิด position ใหม่ใกล้ session จบ"
                ),
            }

    # --- SL Cooldown guard ---
    # หลัง SL โดน → ห้าม BUY ใหม่ SL_COOLDOWN_MINUTES นาที (ยกเว้น hard/final emergency)
    # _portfolio_quick ถูก fetch แล้วด้านบน (ก่อน session block) — reuse โดยไม่ fetch ซ้ำ
    _in_cooldown = (
        _sl_cooldown_until is not None
        and now_thai() < _sl_cooldown_until
        and _portfolio_quick.get("total_gold", 0) <= 1e-6  # ไม่มี position = ห้าม BUY
        and not (
            session and session.get("is_hard_emergency")
        )  # hard/final emergency ยังซื้อได้
        and not (session and session.get("is_final_emergency"))
    )
    if _in_cooldown:
        remaining_cd = (_sl_cooldown_until - now_thai()).total_seconds() / 60
        print(
            f"[SL COOLDOWN] ยังอยู่ใน cooldown — เหลือ {remaining_cd:.0f} นาที (ถึง {_sl_cooldown_until.strftime('%H:%M')}) — HOLD"
        )
        decision = {
            "action": "HOLD",
            "trade_amount_thb": 0,
            "stop_loss_price": 0,
            "take_profit_price": 0,
            "confidence_score": 0.2,
            "reasoning": f"SL Cooldown: เพิ่งโดน SL — รอ {remaining_cd:.0f} นาทีก่อน BUY ใหม่ (ถึง {_sl_cooldown_until.strftime('%H:%M')})",
        }
        if session:
            save_trade(decision)
        return decision

    if session is None:
        print("[SESSION] Outside all trading sessions — ตลาดปิด ไม่สร้าง signal")
        return {
            "action": "HOLD",
            "trade_amount_thb": 0,
            "stop_loss_price": 0,
            "take_profit_price": 0,
            "confidence_score": 0.0,
            "reasoning": "นอก session ทั้งหมด — ตลาดปิด ไม่เทรด",
        }

    # --- Dual loss guard: session + daily ---
    _portfolio_for_guard = _portfolio_quick  # reuse จาก SL cooldown check ด้านบน
    _avg_cost_for_guard = _portfolio_for_guard.get("avg_cost", 0.0)
    daily_pnl = get_daily_pnl(avg_cost=_avg_cost_for_guard)
    # ใช้ quota_start ของ session เพื่อให้ P&L ครอบคลุมช่วงเวลาทั้ง session
    session_pnl = (
        get_session_pnl(
            session["quota_start"].isoformat(), avg_cost=_avg_cost_for_guard
        )
        if session
        else daily_pnl
    )

    # daily loss limit = 2 SL hits worth (cash × RISK_PCT × 2) หรือ MAX_DAILY_LOSS_THB ขั้นต่ำ
    _daily_cash = _portfolio_quick.get("cash_balance", 0.0)
    _daily_loss_limit = max(
        MAX_DAILY_LOSS_THB,
        _daily_cash * RISK_PER_TRADE_PCT / 100 * 2,
    )
    if daily_pnl <= -abs(_daily_loss_limit):
        print(
            f"[RISK] Daily loss {daily_pnl:+,.0f} บาท ≤ -{_daily_loss_limit:,.0f} บาท — HOLD ทั้งวัน"
        )
        decision = {
            "action": "HOLD",
            "trade_amount_thb": 0,
            "stop_loss_price": 0,
            "take_profit_price": 0,
            "confidence_score": 0.1,
            "reasoning": f"ขาดทุนสะสมวันนี้ {daily_pnl:+,.0f} บาท เกินขีดจำกัด {_daily_loss_limit:,.0f} บาท (cash {_daily_cash:,.0f} × {RISK_PER_TRADE_PCT}% × 2) — ระงับการเทรดทั้งวัน",
        }
        save_trade(decision)
        return decision

    # session loss limit = 1 SL hit worth (cash × RISK_PCT) หรือ MAX_SESSION_LOSS_THB ขั้นต่ำ
    _session_cash = _portfolio_quick.get("cash_balance", 0.0)
    _session_loss_limit = max(
        MAX_SESSION_LOSS_THB,
        _session_cash * RISK_PER_TRADE_PCT / 100,
    )
    if session and session_pnl <= -abs(_session_loss_limit):
        print(
            f"[RISK] Session loss {session_pnl:+,.0f} บาท ≤ -{_session_loss_limit:,.0f} บาท — HOLD session นี้"
        )
        decision = {
            "action": "HOLD",
            "trade_amount_thb": 0,
            "stop_loss_price": 0,
            "take_profit_price": 0,
            "confidence_score": 0.1,
            "reasoning": f"ขาดทุน session {session['name']} {session_pnl:+,.0f} บาท เกินขีดจำกัด {_session_loss_limit:,.0f} บาท (cash {_session_cash:,.0f} × {RISK_PER_TRADE_PCT}%) — รอ session ถัดไป",
        }
        save_trade(decision)
        return decision

    print(
        f"[RISK] Session P&L: {session_pnl:+,.0f} บาท (limit: -{_session_loss_limit:,.0f} บาท) | Daily: {daily_pnl:+,.0f} บาท (limit: -{_daily_loss_limit:,.0f} บาท)"
    )

    # --- 1. Indicators (ดึงก่อน guards เพื่อให้ Dashboard มีข้อมูลเสมอ) ---
    print("[1/5] Fetching indicators from Twelve Data (XAU/USD 30m)...")
    try:
        row, _ohlcv = fetch_indicators("30m")
        price = float(row["Close"])
    except Exception as e:
        print(f"[FATAL] ดึง indicator ล้มเหลว — หยุดทำงาน: {e}")
        send_telegram_error(f"FETCH INDICATORS FATAL: {e}")
        raise

    row_5m = None
    if not is_emergency and session and session["phase"] == "quota" and not quota_met:
        print("[1b]  Fetching 5m scalping indicators (RSI+BB+OHLCV = 3 calls)...")
        try:
            row_5m = fetch_indicators_scalping("5m")
        except Exception as e:
            print(f"[WARN] 5m scalping indicators failed: {e}")

    # --- 2. Thai gold price ---
    print("[2/5] Fetching current Thai gold price (Hua Seng Heng 96.5%)...")
    gold_thb = None
    current_gold_thb = None
    try:
        gold_thb = fetch_current_gold_price()
        current_gold_thb = gold_thb["sell"]
    except Exception as e:
        print(f"[WARN] Cannot fetch Thai gold price: {e}")

    # --- 3. Macro ---
    print("[3/5] Fetching macro data...")
    macro = fetch_macro_data()

    # --- 4. News + sentiment ---
    print("[4/5] Fetching news + Gemini sentiment...")
    news = fetch_news_with_sentiment()

    # เก็บข้อมูลทั้งหมดก่อน guards — ป้องกัน Dashboard ว่างเมื่อ blackout / loss guard return เร็ว
    global _last_run_data
    with _last_run_data_lock:
        _last_run_data = {
            "row": row,
            "ohlcv": _ohlcv,
            "macro": macro,
            "gold_thb": gold_thb,
            "news": news,
            "fetched_at": now_thai(),
        }

    # อัพเดท indicator cache — fast_check() ใช้แทนการเรียก Twelve Data ซ้ำ
    with _ind_cache_lock:
        _ind_cache.update({
            "row": row,
            "macro": macro,
            "gold_thb": gold_thb,
            "news": news,
            "fetched_at": now_thai(),
        })

    # Win Rate alert ย้ายไป check_tp_sl_alert() แล้ว (ส่งตี 2 วันละครั้ง)

    # --- TIME-EXIT rule ---
    # กำไร             → รอ TP ต่อเสมอ (ไม่มี time limit)
    # ขาดทุนน้อย       → ยืดถึง TIME_EXIT_EXTEND_MIN (ราคายังไม่วิ่งถึง TP แต่ก็ไม่ได้เสียมาก)
    # ขาดทุน ≥ 40% SL  → ออกที่ TIME_EXIT_MINUTES (เสียพอสมควร ไม่คุ้มรอต่อ)
    # Emergency        → force SELL ทุกกรณีเพื่อนับ quota
    position_age_min = get_open_position_age()
    if (
        position_age_min >= TIME_EXIT_MINUTES
        and _portfolio_for_guard.get("total_gold", 0) > 1e-6
        and not _has_recent_sell_signal(30)
    ):
        _last_buy_for_exit = next(
            (
                t
                for t in fetch_recent_trades(days=7)
                if str(t.get("action", "")).upper() == "BUY"
            ),
            None,
        )
        _sl_exit = (
            float(_last_buy_for_exit.get("stop_loss_price", 0))
            if _last_buy_for_exit
            else 0
        )
        _tp_exit = (
            float(_last_buy_for_exit.get("take_profit_price", 0))
            if _last_buy_for_exit
            else 0
        )
        _entry_exit = (
            (_sl_exit + _tp_exit) / 2
            if (_sl_exit > 0 and _tp_exit > 0)
            else _portfolio_for_guard.get("avg_cost", 0.0)
        )
        _is_exit_emergency = session and session["remaining_min"] <= EMERGENCY_MINUTES

        try:
            _gold_now_exit = fetch_current_gold_price()
            _price_now_exit = _gold_now_exit["buy"]
        except Exception:
            _price_now_exit = 0.0

        _is_profit_exit = (
            _price_now_exit > _entry_exit
            if (_price_now_exit > 0 and _entry_exit > 0)
            else False
        )

        # คำนวณ loss % เทียบ SL distance
        _sl_dist_exit = (
            abs(_entry_exit - _sl_exit) if (_entry_exit > 0 and _sl_exit > 0) else 0
        )
        _loss_now = (
            max(0.0, _entry_exit - _price_now_exit) if _price_now_exit > 0 else 0
        )
        _loss_pct_sl = (_loss_now / _sl_dist_exit * 100) if _sl_dist_exit > 0 else 0
        _small_loss = _loss_pct_sl < TIME_EXIT_LOSS_PCT  # ขาดทุนน้อยกว่า 40% ของ SL

        if not _is_exit_emergency and _is_profit_exit:
            # กำลังกำไร → รอ TP ต่อไม่มีกำหนด
            print(
                f"[TIME-EXIT] age={position_age_min:.0f}m แต่ราคา {_price_now_exit:,.0f} > entry {_entry_exit:,.0f} (กำไร) → รอ TP"
            )
        elif (
            not _is_exit_emergency
            and _small_loss
            and position_age_min < TIME_EXIT_EXTEND_MIN
        ):
            # ขาดทุนน้อย (< 40% SL) + ยังไม่ถึง extend limit → รอต่อ
            print(
                f"[TIME-EXIT] age={position_age_min:.0f}m ขาดทุน {_loss_now:,.0f} THB "
                f"({_loss_pct_sl:.0f}% ของ SL) — น้อย ยืดถึง {TIME_EXIT_EXTEND_MIN} นาที"
            )
        else:
            # ออก: ขาดทุนมาก / ถึง extend limit / emergency
            if _is_exit_emergency:
                _exit_reason = (
                    f"TIME-EXIT Emergency: ถือ {position_age_min:.0f} นาที "
                    f"+ session เหลือ {session['remaining_min']:.0f} นาที — Force SELL"
                )
            elif position_age_min >= TIME_EXIT_EXTEND_MIN:
                _exit_reason = (
                    f"TIME-EXIT: ถือ {position_age_min:.0f} นาที ≥ {TIME_EXIT_EXTEND_MIN} นาที (extend limit) "
                    f"ขาดทุน {_loss_now:,.0f} THB — ปิด position"
                )
            else:
                _exit_reason = (
                    f"TIME-EXIT: ถือ {position_age_min:.0f} นาที ขาดทุน {_loss_now:,.0f} THB "
                    f"({_loss_pct_sl:.0f}% ของ SL ≥ {TIME_EXIT_LOSS_PCT:.0f}%) — ไม่คุ้มรอต่อ"
                )
            print(f"[TIME-EXIT] {_exit_reason}")
            decision = {
                "action": "SELL",
                "trade_amount_thb": round(
                    _portfolio_for_guard.get("total_gold", 0)
                    * _portfolio_for_guard.get("avg_cost", 0)
                ),
                "stop_loss_price": 0,
                "take_profit_price": 0,
                "confidence_score": 0.5,
                "reasoning": _exit_reason,
            }
            save_trade(decision)
            try:
                _tg_send(
                    f"⏱️ <b>TIME-EXIT</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"ถือ position มา <b>{position_age_min:.0f} นาที</b>\n"
                    + (
                        f"⚠️ Emergency: session เหลือ {session['remaining_min']:.0f} นาที\n"
                        if _is_exit_emergency
                        else f"📉 ขาดทุน {_loss_now:,.0f} THB ({_loss_pct_sl:.0f}% ของ SL)\n"
                    )
                    + f"⚠️ ควร <b>SELL</b> เพื่อปิด position\n"
                    f"⏰ {now.strftime('%Y-%m-%d %H:%M:%S')}"
                )
            except Exception:
                pass
            return decision

    # --- 5. Build prompt & call LLM ---
    print("[5/5] Assembling prompt and calling Gemini...")
    portfolio = _portfolio_for_guard  # reuse จาก loss guard ด้านบน ไม่ fetch ซ้ำ
    cash_balance = portfolio.get("cash_balance", 0.0)

    # Higher Timeframe Bias — ดึงแบบ best-effort (ไม่ block ถ้า fail)
    # Emergency run: ใช้ stale cache แทนการยิง API ใหม่ (ประหยัด 6 calls)
    htf_state = "# 0. HIGHER TIMEFRAME BIAS\nN/A — ไม่สามารถดึงข้อมูลได้"  # default ก่อน try
    _htf_bias = "NEUTRAL"  # safe default ใช้ใน scoring และ sizing
    if is_emergency and _htf_cache["data"] is not None:
        print("[5a]  HTF bias — using stale cache (emergency mode, skip 6 API calls)")
        htf_state = generate_htf_state(_htf_cache["data"])
        _htf_bias = _htf_cache["data"].get("bias", "NEUTRAL")
    else:
        print("[5a]  Fetching HTF bias (4h / 1h)...")
        try:
            htf = fetch_htf_bias()
            htf_state = generate_htf_state(htf)
            _htf_bias = htf.get("bias", "NEUTRAL")
            print(f"[HTF] Bias = {_htf_bias}")
        except Exception as e:
            print(f"[WARN] HTF bias failed: {e}")

    portfolio_state = generate_portfolio_state(
        portfolio, current_gold_thb, daily_pnl, session_pnl
    )
    tech_state = generate_tech_state(row)
    macro_state = generate_macro_state(macro)
    news_state = generate_news_state(news)
    _events_upcoming = _get_upcoming_major_events()
    _high_events = _events_upcoming.get("high", [])
    _medium_events = _events_upcoming.get("medium", [])
    if _high_events:
        news_state += f"\n\n🚫 HIGH-IMPACT BLACKOUT: {', '.join(_high_events)} — ห้ามเทรดทุกกรณี รอข่าวผ่านก่อน"
    if _medium_events:
        news_state += f"\n\n⚠️ MEDIUM EVENTS (ประเมินก่อน): {', '.join(_medium_events)} — ไม่ block อัตโนมัติ ให้ประเมินผลกระทบต่อทองก่อนตัดสิน"
    history_state = generate_history_state(fetch_recent_trades(days=3))
    _pnl_summary = fetch_transaction_pnl(days=3)
    if _pnl_summary:
        history_state += "\n\n" + _pnl_summary

    # เพิ่ม 5m scalping data ต่อท้าย tech_state ถ้ามี
    if row_5m:
        tech_state += "\n\n" + generate_scalping_state(row_5m)

    # ตรวจ position age สำหรับ time-based exit
    position_age = get_open_position_age()
    if position_age >= TIME_EXIT_MINUTES:
        print(
            f"[TIME-EXIT] Open position age = {position_age:.0f} min — suggesting close in prompt"
        )

    _has_position = portfolio.get("total_gold", 0.0) > 1e-6
    # ใช้ total_gold จาก transactions เท่านั้น — pending signal ที่ไม่ได้ execute ไม่นับ
    # double BUY ถูกป้องกันโดย validation (total_gold > 0 blocks BUY) อยู่แล้ว

    # --- Item 2: RANGING regime → raise score_threshold ---
    _regime = _detect_market_regime(row)
    _base_thresh = (
        (EMERGENCY_SCORE_THRESHOLD if is_emergency else session["score_threshold"])
        if session
        else 3
    )
    if _regime == "RANGING" and not is_emergency:
        _base_thresh = max(_base_thresh, RANGING_SCORE_THRESHOLD)
        print(f"[RANGING] ตลาด sideways — ขึ้น score_threshold เป็น {_base_thresh}")

    # --- Item 6: Consecutive SL → raise score_threshold ---
    if (
        _consec_sl_count >= CONSEC_SL_TRIGGER
        and _consec_sl_session == session.get("quota_group")
        and not is_emergency
    ):
        _base_thresh = max(_base_thresh, CONSEC_SL_THRESHOLD)
        print(
            f"[CONSEC SL] {_consec_sl_count} SL ติดกัน — ขึ้น score_threshold เป็น {_base_thresh}"
        )

    # --- Alpha mode: full_check() หลัง quota ครบ — ต้องการ setup คุณภาพสูงกว่าปกติ ---
    if alpha_mode and not is_emergency:
        _base_thresh = max(_base_thresh, ALPHA_SCORE_THRESHOLD)
        print(f"[FULL CHECK] alpha_mode — threshold ยกขึ้นเป็น {_base_thresh}")

    # --- Item 1: PRE-CLOSE Decision ---
    global _pre_close_fired_ts
    _pre_close_active = (
        session
        and session["name"] in _GAP_SESSIONS
        and session["remaining_min"] <= PRE_CLOSE_MINUTES
        and portfolio.get("total_gold", 0.0) > 1e-6  # ต้องมีทองจริงใน transactions เท่านั้น
    )
    _pre_close_context = ""
    if _pre_close_active:
        # cooldown 5 นาที ป้องกัน double SELL จาก main loop + mini-check
        _now_ts = now.timestamp()
        if _now_ts - _pre_close_fired_ts < 120:
            print(
                f"[PRE-CLOSE] cooldown active — skip (fired {(_now_ts - _pre_close_fired_ts):.0f}s ago)"
            )
            return {
                "action": "HOLD",
                "trade_amount_thb": 0,
                "stop_loss_price": 0,
                "take_profit_price": 0,
                "confidence_score": 0.0,
                "reasoning": "PRE-CLOSE cooldown — already fired recently",
            }
        try:
            _pc_gold = fetch_current_gold_price()
            _pc_price = _pc_gold.get("buy", 0)
        except Exception:
            _pc_price = 0
        _pc_avg_cost = portfolio.get("avg_cost", 0)
        _pc_is_loss = _pc_price > 0 and _pc_price < _pc_avg_cost
        if _pc_is_loss:
            # ขาดทุน → force-sell ทันที ไม่ส่ง LLM
            _pc_reason = (
                f"PRE-CLOSE FORCE-SELL: session {session['name']} จะปิดใน {session['remaining_min']:.0f} นาที "
                f"และตามด้วย gap ยาว — ราคา {_pc_price:,.0f} < ทุน {_pc_avg_cost:,.0f} THB — บังคับ SELL ตัดขาดทุน"
            )
            print(f"[PRE-CLOSE] {_pc_reason}")
            _pre_close_fired_ts = _now_ts
            decision = {
                "action": "SELL",
                "trade_amount_thb": round(
                    portfolio.get("total_gold", 0) * _pc_avg_cost
                ),
                "stop_loss_price": 0,
                "take_profit_price": 0,
                "confidence_score": 0.7,
                "reasoning": _pc_reason,
            }
            save_trade(decision)
            try:
                _tg_send(
                    f"⚠️ <b>PRE-CLOSE FORCE-SELL</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━\n"
                    f"Session {session['name']} ปิดใน <b>{session['remaining_min']:.0f} นาที</b>\n"
                    f"📉 ขาดทุน: ราคา {_pc_price:,.0f} < ทุน {_pc_avg_cost:,.0f} THB\n"
                    f"⚠️ ตัดขาดทุนก่อนตลาดปิด\n"
                    f"⏰ {now.strftime('%Y-%m-%d %H:%M:%S')}"
                )
            except Exception as _tg_err:
                print(f"[PRE-CLOSE] Telegram failed: {_tg_err}")
            return decision
        else:
            # กำไร → แจ้ง LLM ในบริบท pre-close ให้ตัดสินใจ
            _pc_profit = _pc_price - _pc_avg_cost if _pc_price > 0 else 0
            _pre_close_context = (
                f"\n⚠️ PRE-CLOSE ALERT: session {session['name']} จะปิดใน {session['remaining_min']:.0f} นาที "
                f"ตามด้วย gap ยาว — กำลังกำไร {_pc_profit:+,.0f} THB "
                f"(ราคา {_pc_price:,.0f} ทุน {_pc_avg_cost:,.0f}) "
                f"— พิจารณา SELL เพื่อล็อกกำไร หรือ HOLD ถ้ายังเชื่อมั่นสูง"
            )
            print(f"[PRE-CLOSE] กำไร {_pc_profit:+,.0f} THB — ส่ง LLM ตัดสินใจ")

    session_state = generate_session_state(
        session, trade_count, position_age, has_position=_has_position
    )
    if _pre_close_context:
        session_state += _pre_close_context

    # Pre-compute score สำหรับ emergency gate เท่านั้น — ไม่ส่งให้ LLM
    _news_score = news.get("sentiment_score", 0) if news else 0
    _derived_score = _derive_signal_score(
        row, macro, _news_score, _htf_bias,
        session["name"] if session else "Europe",
    )
    _regime = _detect_market_regime(row)
    print(f"[PRE-COMPUTE] score={_derived_score:+.2f} (emergency gate only) regime={_regime} htf={_htf_bias}")

    _prefix = (
        f"[S1 HTF:{_htf_bias}] "
        f"[S2 regime:{_regime}] "
    )

    # LLM รันทุกครั้ง — ตัดสินใจ BUY/SELL/HOLD จาก indicator โดยตรง (ไม่มี score)
    prompt = create_master_prompt(
        tech_state,
        macro_state,
        news_state,
        history_state,
        portfolio_state,
        session_state,
        htf_state,
        regime=_regime,
        htf_bias=_htf_bias,
        time_exit_hint=time_exit_hint,
    )

    decision = call_llm_with_retry(
        prompt,
        row,
        price,
        macro,
        cash_balance,
        gold_price=gold_thb,
        is_emergency=is_emergency,
        total_gold=portfolio.get("total_gold", 0.0),
        avg_cost=portfolio.get("avg_cost", 0.0),
    )
    if "reasoning" in decision:
        decision["reasoning"] = _prefix + decision["reasoning"]

    # Override TP/SL ด้วย ATR-based calculation — ไม่ใช้ค่าจาก LLM เพราะ LLM อาจ hallucinate
    _action_for_sltp = decision.get("action", "HOLD")
    if _action_for_sltp == "BUY":
        _spread_thb = abs(gold_thb["sell"] - gold_thb["buy"]) if gold_thb else 0
        _sl_py, _tp_py = compute_sl_tp(
            "BUY", price,
            spread_thb=_spread_thb,
        )
        decision["stop_loss_price"] = _sl_py
        decision["take_profit_price"] = _tp_py
        print(f"[SL/TP] fixed: SL={_sl_py:,.2f} (−{MIN_SL_DISTANCE_THB} THB) TP={_tp_py:,.2f} (+{MIN_TP_DISTANCE_THB} THB)")

    # --- Emergency HOLD override: quota ไม่ครบ + LLM ยัง HOLD → บังคับ BUY/SELL ---
    # Soft emergency: force เฉพาะ derived_score ≥ EMERGENCY_MIN_SCORE (Python gate)
    # Hard/Final emergency: force ทุกกรณีเพื่อให้ครบ quota
    # Final emergency (<5 นาที):   force SELL ถ้ามี position, HOLD ถ้าไม่มี
    _total_gold = portfolio.get("total_gold", 0.0)
    # ใช้ total_gold จาก transactions จริงเท่านั้น — ไม่ fake จาก pending signal
    # emergency force BUY ถ้าไม่มีทองจริง, force SELL ถ้ามีทองจริง
    _is_soft_emergency = session.get("is_soft_emergency", False) if session else False
    _is_hard_emergency = session.get("is_hard_emergency", False) if session else False
    _is_final_emergency = session.get("is_final_emergency", False) if session else False
    if (
        session is not None
        and trade_count < QUOTA_MIN_TRADES
        and decision.get("action", "HOLD") == "HOLD"
        and (_is_soft_emergency or _is_hard_emergency or _is_final_emergency)
    ):
        _forced = "SELL" if _total_gold > 1e-6 else "BUY"
        # _derived_score คำนวณแล้วก่อน LLM — ใช้ค่าเดิมไม่ต้องคำนวณซ้ำ
        _position_age = get_open_position_age()
        _fresh_position = _total_gold > 1e-6 and _position_age < EMERGENCY_MINUTES

        if _is_final_emergency and _total_gold <= 1e-6:
            # Final + ไม่มี position → ไม่เปิด BUY ใหม่เพราะเวลาไม่พอ BUY+SELL ก่อน session จบ
            print(
                "[FINAL EMERGENCY] ไม่มี position — HOLD (เวลาไม่พอเปิด BUY ใหม่ก่อน session จบ)"
            )
        elif _fresh_position and _forced == "SELL" and not _is_final_emergency:
            # เพิ่งซื้อใน session นี้ + ยังไม่ถึง final → รอ tight SL/TP ปิดเอง
            print(
                f"[EMERGENCY] ข้าม force SELL — position อายุ {_position_age:.0f} นาที < {EMERGENCY_MINUTES} นาที "
                f"(เพิ่งซื้อ) รอ SL/TP แทน"
            )
        elif _is_soft_emergency and _derived_score < EMERGENCY_MIN_SCORE:
            print(
                f"[SOFT EMERGENCY] score={_derived_score:+.2f} < EMERGENCY_MIN_SCORE={EMERGENCY_MIN_SCORE} "
                f"— ไม่ force trade เพราะสัญญาณแย่เกินไป"
            )
        else:
            tier = (
                "FINAL"
                if _is_final_emergency
                else "HARD"
                if _is_hard_emergency
                else "SOFT"
            )
            print(
                f"[{tier} EMERGENCY] LLM HOLD แต่ quota ไม่ครบ ({trade_count}/{QUOTA_MIN_TRADES}) score={_derived_score:+.2f} — บังคับ {_forced}"
            )
            decision["action"] = _forced
            decision["trade_amount_thb"] = MIN_TRADE_AMOUNT_THB
            decision["confidence_score"] = 0.6
            decision["reasoning"] = (
                f"{tier} EMERGENCY override: quota {trade_count}/{QUOTA_MIN_TRADES} ไม่ครบ "
                f"เหลือ {session['remaining_min']:.0f} นาที score={_derived_score:+.2f} — บังคับ {_forced} เพื่อให้ครบ quota"
            )
            # ติด flag tier เพื่อให้ SL/TP override รู้ว่าต้องใช้ระยะแคบแค่ไหน
            decision["_emergency_tier"] = tier

    # --- Override SL/TP ด้วยการคำนวณจาก ATR ตาม session (BUY เท่านั้น) ---
    # SELL = ปิด long position ไม่ใช่เปิด short → ไม่คำนวณ SL/TP ใหม่ ไม่ size position ใหม่
    _action = decision.get("action", "HOLD")
    _emerg_tier = decision.pop("_emergency_tier", None)  # ดึง flag แล้วลบออก (ทุก action)
    if _action == "BUY":
        _entry_thb = (
            current_gold_thb if (current_gold_thb and current_gold_thb > 0) else price
        )
        # spread สำหรับ BID anchor — monitor ใช้ BID ดังนั้น SL/TP ต้องวัดจาก BID ด้วย
        _spread = abs(gold_thb["sell"] - gold_thb["buy"]) if gold_thb else 0
        _bid_entry = _entry_thb - _spread  # BID ณ เวลา BUY = ASK - spread

        if _emerg_tier == "FINAL":
            # 5 นาทีสุดท้าย: SL/TP แคบมาก ปิดเร็วจาก price noise
            _sl = round(_bid_entry - FINAL_SL_THB, 2)
            _tp = round(_bid_entry + FINAL_TP_THB, 2)
            print(
                f"[SL/TP] FINAL EMERGENCY — SL={FINAL_SL_THB} THB, TP={FINAL_TP_THB} THB (ปิดเร็ว)"
            )
        elif _emerg_tier in ("HARD", "SOFT"):
            # 15-5 นาที: tight SL/TP สำหรับ emergency
            _sl = round(_bid_entry - EMERGENCY_SL_THB, 2)
            _tp = round(_bid_entry + EMERGENCY_TP_THB, 2)
            print(
                f"[SL/TP] {_emerg_tier} EMERGENCY — SL={EMERGENCY_SL_THB} THB, TP={EMERGENCY_TP_THB} THB (tight)"
            )
        else:
            # ปกติ: fixed distance ตาม MIN_SL/TP_DISTANCE_THB
            _sl, _tp = compute_sl_tp(_action, _entry_thb, spread_thb=_spread)
            print(
                f"[SL/TP] fixed: SL={_sl:,.2f} (−{MIN_SL_DISTANCE_THB} THB) TP={_tp:,.2f} (+{MIN_TP_DISTANCE_THB} THB)"
            )

        # --- Item 9: SL ห่าง Round Number ---
        _round_unit = 100  # ทองไทยเลขกลม 100 บาท
        _nearest_round = round(_sl / _round_unit) * _round_unit
        if abs(_sl - _nearest_round) <= SL_ROUND_BUFFER_THB:
            if _action == "BUY":
                _sl = round(_sl - SL_ROUND_SHIFT_THB, 2)  # ขยับลงไปอีก (ห่างจากราคาเข้า)
            else:
                _sl = round(_sl + SL_ROUND_SHIFT_THB, 2)  # ขยับขึ้นไปอีก
            print(
                f"[SL ROUND] SL ใกล้เลขกลม {_nearest_round:,.0f} — ขยับ {SL_ROUND_SHIFT_THB} THB → SL={_sl:,.0f}"
            )

        print(f"[SL/TP] Entry={_entry_thb:,.0f} → SL={_sl:,.0f} TP={_tp:,.0f} THB")
        decision["stop_loss_price"] = _sl
        decision["take_profit_price"] = _tp

        # trade_amount_thb = MIN_TRADE_AMOUNT_THB (1,000 บาท) ตาย — set โดย validator แล้ว
        print(f"[SIZING] fixed trade amount = {decision['trade_amount_thb']:,} บาท")

    print(f"\n{'-' * 55}")
    print(
        f"  Session     : {session['name'] if session else 'N/A'} | "
        f"{'Phase 1 Alpha' if session and session['phase'] == 'alpha' else 'Phase 2 Quota' if session else 'N/A'}"
    )
    print(f"  Action      : {decision.get('action')}")
    print(f"  Trade Amount: {decision.get('trade_amount_thb', 0):,.0f} บาท")
    print(f"  Stop Loss   : {decision.get('stop_loss_price')} THB")
    print(f"  Take Profit : {decision.get('take_profit_price')} THB")
    print(f"  Confidence  : {float(decision.get('confidence_score', 0)):.0%}")
    print(f"\n  Reasoning:\n  {decision.get('reasoning')}")
    print(sep)

    # ใส่ราคาทองจริง (ฮั่วเซ่งเฮง) ก่อน save เพื่อส่งไป Trade Log API
    _action_final = decision.get("action", "HOLD").upper()
    if _action_final in ("BUY", "SELL") and gold_thb:
        decision["log_price"] = (
            gold_thb.get("sell") if _action_final == "BUY" else gold_thb.get("buy")
        )

    # บันทึก BUY/SELL เสมอ, บันทึก HOLD เฉพาะเมื่ออยู่ใน session จริง
    if _action_final in ("BUY", "SELL") or session is not None:
        save_trade(decision)
    if _action_final in ("BUY", "SELL"):
        send_telegram_notification(decision, gold_thb, session)
    # execute_trade ถูกปิดไว้ — ให้ผู้ใช้บันทึก transaction เองในหน้า Transaction
    decision.pop("_warnings", None)
    return decision


# ==========================================
# 11. FAST CHECK & FULL CHECK
# ==========================================

def _compute_fast_score(
    row: dict,
    session_name: str = "Europe",
    live_bid: float = 0.0,
    macro: dict = None,
    news_score: int = 0,
) -> float:
    """
    Pre-filter score จาก cached indicators + live price — ไม่เรียก API ใหม่
    BB(±2) + RSI(±2) + Macro(±2) + News(±1)  ช่วง: ~-7 ถึง +7
    ≥ +3.0 = trigger full run_agent(), ≤ -3.0 = trigger full run_agent()
    """
    score = 0.0
    rsi = float(row.get("RSI", 50))
    bb_upper = float(row.get("BB_Upper") or 0)
    bb_lower = float(row.get("BB_Lower") or 0)
    bb_mid = float(row.get("BB_Mid") or 0)
    price = live_bid if live_bid > 0 else float(row.get("Close") or 0)

    # BB position
    if bb_upper > bb_lower > 0 and price > 0:
        if price <= bb_lower:
            score += 2.0
        elif bb_mid > 0 and price <= bb_mid:
            score += 1.0
        elif price >= bb_upper:
            score -= 2.0
        elif bb_mid > 0 and price >= bb_mid:
            score -= 1.0

    # RSI mean-reversion
    if rsi < 30:
        score += 2.0
    elif rsi < 45:
        score += 1.0
    elif rsi > 70:
        score -= 2.0
    elif rsi > 55:
        score -= 1.0

    # Macro (simplified — ป้องกัน false trigger เมื่อ DXY พุง / VIX ต่ำ)
    if macro:
        roc_dxy = macro.get("ROC_DXY")
        if isinstance(roc_dxy, (int, float)):
            score += 0.5 if roc_dxy < 0 else -0.5
        roc_usdthb = macro.get("ROC_USD_THB")
        if isinstance(roc_usdthb, (int, float)):
            score += 0.5 if roc_usdthb > 0 else -0.5
        vix = macro.get("VIX")
        if isinstance(vix, (int, float)):
            score += 1.0 if vix > 20 else (-1.0 if vix < 15 else 0.0)

    # News sentiment (clamp ±1 เพื่อไม่ให้ dominate)
    if news_score != 0:
        score += max(-1.0, min(1.0, float(news_score)))

    return round(score, 2)


def refresh_indicators() -> bool:
    """
    ดึง indicator XAU/USD 30m ใหม่ทุก 5 นาที — ไม่เรียก LLM, ไม่นับ quota
    อัพเดท _ind_cache เพื่อให้ fast_check() ใช้ค่าล่าสุดเสมอ
    คืน True ถ้าสำเร็จ, False ถ้าล้มเหลว
    """
    if get_current_session() is None:
        return False  # ตลาดปิด ไม่ดึง
    try:
        row, _ = fetch_indicators("30m")
        gold_thb = fetch_current_gold_price()
        macro = fetch_macro_data()
        news = fetch_news_with_sentiment()
        with _ind_cache_lock:
            _ind_cache.update({
                "row": row,
                "macro": macro,
                "gold_thb": gold_thb,
                "news": news,
                "fetched_at": now_thai(),
            })
        print(
            f"[IND REFRESH] ✅ indicators updated — "
            f"RSI={row.get('RSI', '?'):.1f} "
            f"BB_Mid={row.get('BB_Mid', '?'):.1f} "
            f"Close={row.get('Close', '?'):.2f}"
        )
        return True
    except Exception as e:
        print(f"[IND REFRESH] ❌ failed: {e}")
        return False


def fast_check() -> dict:
    """
    Pre-filter ทุก 5 นาที: ใช้ cached 30m indicators + live price จาก Hua Seng Heng
    ไม่เรียก Twelve Data / LLM เพิ่มเติม ถ้า fast_score ต่ำกว่า threshold
    ถ้า fast_score >= FAST_CHECK_SCORE_THRESHOLD → trigger run_agent() เต็มรูปแบบ
    มี cooldown 45 นาที หลัง trigger — break cooldown เมื่อ |score| เพิ่มขึ้น
    """
    now = now_thai()

    # ตรวจ indicator cache — refresh_indicators_job ดึงใหม่ทุก 5 นาที
    # ถ้า cache ว่าง หรือเก่า > 6 นาที = refresh job ขาด → fallback full run
    _IND_STALE_MIN = 6
    with _ind_cache_lock:
        cached_row = _ind_cache.get("row")
        fetched_at = _ind_cache.get("fetched_at")
        cached_macro = _ind_cache.get("macro")
        cached_news = _ind_cache.get("news")
        cached_gold_thb = _ind_cache.get("gold_thb")

    cache_age_min = (
        (now - fetched_at).total_seconds() / 60
        if fetched_at else 9999
    )

    if cached_row is None or cache_age_min > _IND_STALE_MIN:
        print(f"[FAST CHECK] cache เก่า {cache_age_min:.0f} min > {_IND_STALE_MIN} min (refresh job ขาด) — trigger full run")
        return run_agent()

    # Live price จาก Hua Seng Heng — cache มี gold_thb อยู่แล้ว ใช้โดยตรงไม่ต้องดึงซ้ำ
    if cached_gold_thb and cached_gold_thb.get("buy", 0) > 0:
        live_bid = float(cached_gold_thb["buy"])
        live_ask = float(cached_gold_thb.get("sell", live_bid))
    else:
        try:
            gold_thb_live = fetch_current_gold_price()
            live_bid = gold_thb_live["buy"]
            live_ask = gold_thb_live["sell"]
        except Exception as e:
            print(f"[FAST CHECK] Live price failed: {e} — HOLD")
            _d = {
                "action": "HOLD", "trade_amount_thb": 0,
                "stop_loss_price": 0, "take_profit_price": 0,
                "confidence_score": 0.5,
                "reasoning": f"fast_check: live price error — {e}",
            }
            save_trade(_d)
            return _d

    # Session guard
    session = get_current_session(now)
    if session is None:
        return {
            "action": "HOLD", "trade_amount_thb": 0,
            "stop_loss_price": 0, "take_profit_price": 0,
            "confidence_score": 0.0,
            "reasoning": "fast_check: นอก session — ตลาดปิด",
        }

    _cached_news_score = cached_news.get("sentiment_score", 0) if cached_news else 0

    # live_bid อยู่ในหน่วย THB, BB bands อยู่ในหน่วย USD — แปลงโดยใช้ ratio จาก cache
    # ratio = Close_USD / gold_thb_buy ตอน build cache (ทั้งคู่เป็นเวลาเดียวกัน → ratio แม่น)
    _cached_close_usd = float(cached_row.get("Close", 0)) if cached_row else 0
    _cached_gold_buy_thb = float((cached_gold_thb or {}).get("buy", 0))
    if _cached_close_usd > 0 and _cached_gold_buy_thb > 0:
        live_bid_usd = live_bid * (_cached_close_usd / _cached_gold_buy_thb)
    else:
        live_bid_usd = _cached_close_usd  # fallback: ใช้ Close เดิม

    fast_score = _compute_fast_score(
        cached_row, session["name"],
        live_bid=live_bid_usd,   # ส่ง USD equivalent แทน THB
        macro=cached_macro,
        news_score=_cached_news_score,
    )
    print(
        f"[FAST CHECK] {now.strftime('%H:%M:%S')} | "
        f"BID={live_bid:,.0f} ASK={live_ask:,.0f} THB | "
        f"fast_score={fast_score:+.2f} | cache_age={cache_age_min:.0f}min"
    )

    # Cooldown — break ถ้า |score| เพิ่มขึ้น ≥1.0 หรือมีทองและ SELL signal แรง
    with _fast_check_lock:
        cd_until = _fast_check_state.get("cooldown_until")
        last_score = _fast_check_state.get("last_trigger_score")

    in_cooldown = cd_until is not None and now < cd_until
    score_improved = last_score is not None and abs(fast_score) >= abs(last_score) + 1.0

    # Bypass cooldown: มีทองอยู่ + SELL signal แรง → ต้องการ exit ไม่รอ cooldown
    _pf_quick = fetch_portfolio()
    has_pos = _pf_quick.get("total_gold", 0) > 1e-6
    sell_bypass = has_pos and fast_score <= -FAST_CHECK_SCORE_THRESHOLD

    if in_cooldown and not score_improved and not sell_bypass:
        cd_min = (cd_until - now).total_seconds() / 60
        print(f"[FAST CHECK] cooldown {cd_min:.0f} min เหลือ (score ไม่เพิ่ม) — HOLD")
        _d = {
            "action": "HOLD", "trade_amount_thb": 0,
            "stop_loss_price": 0, "take_profit_price": 0,
            "confidence_score": 0.5,
            "reasoning": f"fast_check cooldown: {cd_min:.0f} min เหลือ (score={fast_score:+.2f})",
        }
        save_trade(_d)
        return _d

    if sell_bypass:
        print(f"[FAST CHECK] sell bypass: มีทอง + score={fast_score:+.2f} ≤ -{FAST_CHECK_SCORE_THRESHOLD} — ข้าม cooldown")
    elif in_cooldown and score_improved:
        print(f"[FAST CHECK] cooldown break! |score| {abs(last_score):.2f} → {abs(fast_score):.2f}")

    # Pre-filter: score ต่ำเกินไป → HOLD ทันที ไม่เรียก LLM
    if abs(fast_score) < FAST_CHECK_SCORE_THRESHOLD:
        print(f"[FAST CHECK] |fast_score|={abs(fast_score):.2f} < {FAST_CHECK_SCORE_THRESHOLD} — HOLD ไม่ trigger full check")
        _d = {
            "action": "HOLD", "trade_amount_thb": 0,
            "stop_loss_price": 0, "take_profit_price": 0,
            "confidence_score": 0.5,
            "reasoning": f"fast_check: score {fast_score:+.2f} ไม่ผ่าน threshold {FAST_CHECK_SCORE_THRESHOLD}",
        }
        save_trade(_d)
        return _d

    # score ผ่าน → trigger full agent แล้วตั้ง cooldown ตามผลลัพธ์จริง
    with _fast_check_lock:
        _fast_check_state["last_trigger_score"] = fast_score

    print(f"[FAST CHECK] fast_score={fast_score:+.2f} >= {FAST_CHECK_SCORE_THRESHOLD} → trigger run_agent()")
    result = run_agent()

    _result_action = result.get("action", "HOLD")
    if _result_action == "BUY":
        _cd_min = FAST_CHECK_COOLDOWN_MIN  # 45 min — มี position แล้ว cash หมด
    elif _result_action == "SELL":
        _cd_min = 10  # 10 min — ปิด position แล้ว cash กลับมา รอสั้นพอ re-entry ได้เร็ว
    else:
        _cd_min = 15  # 15 min — HOLD รอ re-evaluate
    with _fast_check_lock:
        _fast_check_state["cooldown_until"] = now + timedelta(minutes=_cd_min)
    print(f"[FAST CHECK] cooldown {_cd_min} นาที (action={_result_action})")
    return result


def full_check() -> dict:
    """
    Alpha-quality check หลัง quota ครบ (ทุก 45 นาที)
    ใช้ threshold สูง (ALPHA_SCORE_THRESHOLD) — หาเฉพาะ setup คุณภาพสูง
    - LLM ตอบ HOLD   → cooldown 45 นาที (ไม่รันซ้ำเร็ว)
    - LLM ตอบ BUY/SELL → cooldown 6 ชั่วโมง + set fast_check cooldown (M-01)
    """
    global _full_check_cooldown_until
    now = now_thai()

    with _full_check_lock:
        if _full_check_cooldown_until and now < _full_check_cooldown_until:
            cd_min = (_full_check_cooldown_until - now).total_seconds() / 60
            print(f"[FULL CHECK] cooldown {cd_min:.0f} min เหลือ — skip")
            return {"action": "HOLD", "trade_amount_thb": 0, "stop_loss_price": 0,
                    "take_profit_price": 0, "confidence_score": 0.5,
                    "reasoning": f"full_check cooldown: {cd_min:.0f} min เหลือ"}

    print("[FULL CHECK] Alpha mode — threshold สูง (quota ครบแล้ว)")
    result = run_agent(alpha_mode=True)

    action = result.get("action", "HOLD")
    with _full_check_lock:
        if action in ("BUY", "SELL"):
            _full_check_cooldown_until = now + timedelta(hours=6)
            # M-01: coordinate กับ fast_check — ไม่ให้ trigger run_agent() ซ้ำ
            with _fast_check_lock:
                _fast_check_state["cooldown_until"] = now + timedelta(hours=6)
                _fast_check_state["last_trigger_score"] = 4.0
        else:
            _full_check_cooldown_until = now + timedelta(minutes=45)

    return result


# ==========================================
# ENTRY POINT
# ==========================================
if __name__ == "__main__":
    try:
        run_agent()
    except KeyboardInterrupt:
        print("\n[INFO] Agent stopped by user.")
    except Exception as e:
        print(f"\n[FATAL] Agent crashed: {e}")
        send_telegram_error(f"AGENT CRASHED: {e}")
        raise
