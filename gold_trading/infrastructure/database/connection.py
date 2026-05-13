"""Database connection factory — SQLite or Postgres, with retry."""
from __future__ import annotations
import sqlite3
import time
from ...config.settings import DB_FILE, DATABASE_URL, DB_IS_POSTGRES


def get_connection():
    """Open and return a DB connection.  Caller must close."""
    if DB_IS_POSTGRES:
        import psycopg2
        import psycopg2.extras
        last_err = None
        for attempt in range(3):
            try:
                return psycopg2.connect(DATABASE_URL)
            except Exception as e:
                last_err = e
                if attempt < 2:
                    wait = 2 ** attempt
                    print(f"[WARN] DB connect failed (attempt {attempt+1}/3), retry in {wait}s: {e}")
                    time.sleep(wait)
        raise last_err
    else:
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row
        return conn


def init_db() -> None:
    """Create all tables on startup if they don't exist."""
    if DB_IS_POSTGRES:
        import psycopg2
        conn = psycopg2.connect(DATABASE_URL)
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id SERIAL PRIMARY KEY, timestamp TEXT, action TEXT,
                    trade_amount_thb REAL DEFAULT 0, stop_loss_price REAL,
                    take_profit_price REAL, confidence_score REAL, reasoning TEXT
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS news_cache (
                    key TEXT PRIMARY KEY, data TEXT, expires TEXT
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY, timestamp TEXT, type TEXT,
                    gold_weight REAL, price_per_unit REAL, note TEXT
                )""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS portfolio_config (
                    id INTEGER PRIMARY KEY, cash_balance REAL DEFAULT 0
                )""")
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
                id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, action TEXT,
                trade_amount_thb REAL DEFAULT 0, stop_loss_price REAL,
                take_profit_price REAL, confidence_score REAL, reasoning TEXT
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS news_cache (
                key TEXT PRIMARY KEY, data TEXT, expires TEXT
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, type TEXT,
                gold_weight REAL, price_per_unit REAL, note TEXT
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS portfolio_config (
                id INTEGER PRIMARY KEY, cash_balance REAL DEFAULT 0
            )""")
        conn.execute("INSERT OR IGNORE INTO portfolio_config (id, cash_balance) VALUES (1, 1500)")
        conn.commit()
        conn.close()
