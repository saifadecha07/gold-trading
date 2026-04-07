import sys
import os
import requests
from dotenv import load_dotenv

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8")

load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")

if not BOT_TOKEN or not CHAT_ID:
    print("[ERROR] ยังไม่ได้ตั้งค่า TELEGRAM_BOT_TOKEN หรือ TELEGRAM_CHAT_ID ใน .env")
    exit(1)

url     = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
payload = {"chat_id": CHAT_ID, "text": "✅ ทดสอบ Telegram — ระบบ Gold Trade Dashboard ใช้งานได้ปกติ", "parse_mode": "HTML"}

resp = requests.post(url, json=payload, timeout=10)
if resp.status_code == 200:
    print("[OK] ส่งข้อความสำเร็จ!")
else:
    print(f"[ERROR] {resp.status_code}: {resp.text}")
