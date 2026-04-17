"""
test_send_log.py — ทดสอบการส่ง Trade Log จากระบบจริง

Flow จริงของเว็บ:
    Frontend กด "Run Agent"
    → POST /api/decision
    → agent.run_agent()
    → save_trade(decision)
    → send_trade_log(decision, gold_price)   ← ส่งไป GoldTrade API

ไฟล์นี้จำลอง decision object ที่เหมือนของจริง แล้วส่งผ่าน send_trade_log โดยตรง
"""

import os, json
os.environ.setdefault("GEMINI_API_KEY",      "dummy")
os.environ.setdefault("FINNHUB_API_KEY",     "dummy")
os.environ.setdefault("TWELVE_DATA_API_KEY", "dummy")
os.environ["GOLDTRADE_API_KEY"] = "27c8002474a5edae166c937a31dd44d0c7f4e303df8e4be534399748eeb01bb9"

import gold_agent as agent

# ── จำลอง decision object ที่ run_agent() สร้างจริง ──────────────────────────
# โครงสร้างนี้ตรงกับที่ save_trade() และ send_trade_log() รับ

MOCK_DECISIONS = {
    "BUY": {
        "action":            "BUY",
        "trade_amount_thb":  50000,
        "stop_loss_price":   3250.0,
        "take_profit_price": 3400.0,
        "confidence_score":  0.78,
        "reasoning":         "RSI oversold (28.5), ราคาแตะ BB Lower, EMA14 ตัดขึ้น EMA30 — สัญญาณ bullish reversal",
    },
    "SELL": {
        "action":            "SELL",
        "trade_amount_thb":  50000,
        "stop_loss_price":   3400.0,
        "take_profit_price": 3250.0,
        "confidence_score":  0.72,
        "reasoning":         "RSI overbought (74.2), ราคาแตะ BB Upper, MACD histogram ลดลง — momentum อ่อนแรง",
    },
    "HOLD": {
        "action":            "HOLD",
        "trade_amount_thb":  0,
        "stop_loss_price":   None,
        "take_profit_price": None,
        "confidence_score":  0.55,
        "reasoning":         "ตลาดผันผวน DXY แข็งค่า, VIX สูง — รอสัญญาณชัดเจนก่อนเข้า",
    },
}

# ── จำลอง gold_price จาก fetch_current_gold_price() ─────────────────────────
MOCK_GOLD_PRICE = {
    "buy":  4850.0,   # ราคาที่ร้านขายให้เรา  (เราใช้ BUY)
    "sell": 4750.0,   # ราคาที่ร้านรับซื้อคืน (เราใช้ SELL)
}


def test(action: str):
    decision   = MOCK_DECISIONS[action.upper()]
    gold_price = MOCK_GOLD_PRICE

    print(f"\n{'='*55}")
    print(f"  ทดสอบส่ง: {action.upper()}")
    print(f"{'='*55}")

    # แสดง payload จริงที่จะส่ง (เหมือนใน send_trade_log)
    price = "MARKET"
    if action == "BUY":
        price = gold_price["sell"]   # ร้านขาย → เราจ่าย
    elif action == "SELL":
        price = gold_price["buy"]    # ร้านรับซื้อ → เราได้รับ

    payload = {
        "action":           decision["action"],
        "price":            price,
        "reason":           decision["reasoning"],
        "confidence":       decision["confidence_score"],
        "trade_amount_thb": decision["trade_amount_thb"],
    }
    print(f"\n  Payload ที่ส่งไป API:")
    print(json.dumps(payload, ensure_ascii=False, indent=4))

    # ส่งจริงผ่าน send_trade_log (เหมือน flow ของ run_agent())
    print(f"\n  กำลังส่ง...")
    agent.send_trade_log(decision, gold_price)


if __name__ == "__main__":
    import sys
    action = sys.argv[1].upper() if len(sys.argv) > 1 else "HOLD"
    if action not in ("BUY", "SELL", "HOLD"):
        print("ใช้: python test_send_log.py [BUY|SELL|HOLD]")
    else:
        test(action)
