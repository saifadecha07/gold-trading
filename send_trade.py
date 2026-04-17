"""
send_trade.py — ส่ง Trade Log ไปยัง GoldTrade Logs API

วิธีใช้:
    python send_trade.py BUY 4850.00 "ราคาทองปรับตัวขึ้น RSI oversold"
    python send_trade.py SELL MARKET "เป้าหมายกำไรถึงแล้ว"
    python send_trade.py HOLD MARKET "ตลาดผันผวน รอสัญญาณชัดเจน"
"""

import sys
import requests

API_KEY  = "27c8002474a5edae166c937a31dd44d0c7f4e303df8e4be534399748eeb01bb9"
BASE_URL = "https://goldtrade-logs-api.poonnatuch.workers.dev"


def send(action: str, price, reason: str):
    action = action.upper()
    if action not in ("BUY", "SELL", "HOLD"):
        print(f"[ERROR] action ต้องเป็น BUY / SELL / HOLD เท่านั้น (ได้รับ: '{action}')")
        sys.exit(1)

    # แปลง price เป็น float ถ้าไม่ใช่ "MARKET"
    if str(price).upper() != "MARKET":
        try:
            price = float(price)
        except ValueError:
            print(f"[ERROR] price ต้องเป็นตัวเลข หรือ 'MARKET' (ได้รับ: '{price}')")
            sys.exit(1)
    else:
        price = "MARKET"

    body = {
        "action": action,
        "price":  price,
        "reason": reason,
    }

    print(f"\n>>> กำลังส่ง: {body}")

    resp = requests.post(
        f"{BASE_URL}/logs",
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type":  "application/json",
        },
        json=body,
        timeout=10,
    )

    if resp.status_code == 201:
        data = resp.json().get("data", {})
        print(f"[OK] ส่งสำเร็จ — id={data.get('id')}  created_at={data.get('created_at')}")
    else:
        print(f"[FAIL] HTTP {resp.status_code}: {resp.text}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(1)

    _, action, price, reason = sys.argv
    send(action, price, reason)
