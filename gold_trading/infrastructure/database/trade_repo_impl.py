"""Concrete implementation of ITradeRepository."""
from __future__ import annotations
from datetime import datetime

from ...domain.entities.trade import Trade, TradeAction
from ...domain.repositories.trade_repository import ITradeRepository
from ...config.settings import DB_IS_POSTGRES
from .connection import get_connection


class TradeRepository(ITradeRepository):
    def save(self, trade: Trade) -> int:
        conn = get_connection()
        ph = "%s" if DB_IS_POSTGRES else "?"
        sql = (
            f"INSERT INTO trades (timestamp, action, trade_amount_thb, stop_loss_price,"
            f" take_profit_price, confidence_score, reasoning) VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph})"
        )
        params = (
            trade.timestamp.isoformat(),
            trade.action.value,
            trade.trade_amount_thb,
            trade.stop_loss_price,
            trade.take_profit_price,
            trade.confidence_score,
            trade.reasoning,
        )
        try:
            if DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    conn.commit()
                    return cur.lastrowid or 0
            else:
                cur = conn.execute(sql, params)
                conn.commit()
                return cur.lastrowid
        finally:
            conn.close()

    def get_recent(self, limit: int = 10) -> list[Trade]:
        conn = get_connection()
        ph = "%s" if DB_IS_POSTGRES else "?"
        sql = f"SELECT * FROM trades ORDER BY id DESC LIMIT {ph}"
        try:
            if DB_IS_POSTGRES:
                import psycopg2.extras
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(sql, (limit,))
                    rows = cur.fetchall()
            else:
                rows = conn.execute(sql, (limit,)).fetchall()
            return [self._row_to_trade(r) for r in rows]
        finally:
            conn.close()

    def get_last_buy(self) -> Trade | None:
        conn = get_connection()
        sql = "SELECT * FROM trades WHERE action='BUY' ORDER BY id DESC LIMIT 1"
        try:
            if DB_IS_POSTGRES:
                import psycopg2.extras
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(sql)
                    row = cur.fetchone()
            else:
                row = conn.execute(sql).fetchone()
            return self._row_to_trade(row) if row else None
        finally:
            conn.close()

    def get_last_sl_hit_time(self) -> datetime | None:
        conn = get_connection()
        ph = "%s" if DB_IS_POSTGRES else "?"
        sql = f"SELECT timestamp FROM trades WHERE action='SELL' AND reasoning LIKE {ph} ORDER BY id DESC LIMIT 1"
        try:
            if DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute(sql, ("%SL%",))
                    row = cur.fetchone()
            else:
                row = conn.execute(sql, ("%SL%",)).fetchone()
            if row:
                ts = row[0] if not isinstance(row, dict) else row["timestamp"]
                return datetime.fromisoformat(ts) if ts else None
        finally:
            conn.close()
        return None

    @staticmethod
    def _row_to_trade(row) -> Trade:
        d = dict(row)
        return Trade(
            id=d["id"],
            action=TradeAction(d["action"]),
            trade_amount_thb=d["trade_amount_thb"],
            stop_loss_price=d["stop_loss_price"],
            take_profit_price=d["take_profit_price"],
            confidence_score=d["confidence_score"],
            reasoning=d["reasoning"],
            timestamp=datetime.fromisoformat(d["timestamp"]) if d.get("timestamp") else datetime.utcnow(),
        )
