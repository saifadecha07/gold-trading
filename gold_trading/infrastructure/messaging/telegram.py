"""Adapter — Telegram notification."""
from __future__ import annotations
import requests

from ...config.settings import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
from ...domain.entities.trade import Trade, TradeAction
from ...domain.entities.session import TradingSession
from ...domain.value_objects.gold_price import GoldPrice


class TelegramNotifier:
    def notify(self, trade: Trade, gold_price: GoldPrice | None, session: TradingSession | None) -> None:
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            return
        msg = self._build_message(trade, gold_price, session)
        self._send(msg)

    def _send(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        try:
            resp = requests.post(url, json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": "Markdown",
            }, timeout=10)
            resp.raise_for_status()
        except Exception as e:
            print(f"[WARN] Telegram send failed: {e}")

    @staticmethod
    def _build_message(trade: Trade, gold: GoldPrice | None, session: TradingSession | None) -> str:
        action = trade.action.value
        emoji = "🟢" if action == "BUY" else "🔴" if action == "SELL" else "⚪"
        price_info = f"\nราคา: {gold.sell if action == 'BUY' else gold.buy:,.0f} บาท" if gold else ""
        session_info = f"\nSession: {session.name}" if session else ""
        return (
            f"{emoji} *{action}*{price_info}{session_info}\n"
            f"Amount: {trade.trade_amount_thb:,.0f} บาท\n"
            f"SL: {trade.stop_loss_price:,.0f} | TP: {trade.take_profit_price:,.0f}\n"
            f"Confidence: {trade.confidence_score:.0%}\n"
            f"_{trade.reasoning[:200]}_"
        )
