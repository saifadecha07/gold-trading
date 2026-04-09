# คู่มือการส่งข้อมูล Trade Log — GoldTrade Logs API

## README FIRST **MOST IMPORTANT**

ดังที่ได้แจ้งไปในคาบเรียน (31/03/2026) และอัปเดตเพิ่มเติม (09/04/2026)

1. เมื่อมี Signal เกิดขึ้นจะต้องทำการส่งผลลัพธ์มาที่ระบบเพื่อทำการเก็บ Log **ทุกครั้ง**
2. การเทรดจริงจะต้องดำเนินการ**ภายใน 1 นาที**หลังจาก Signal นั้นเกิดขึ้นโดยเวลาจะอิงตามบนระบบ `Trade Log` เป็นหลัก
3. Action ที่เกิดขึ้นจริงในการเทรด จะต้อง**ตรงกับ Action ที่บันทึกไว้ใน Log** ในช่วงเวลาเดียวกันที่สามารถตรวจสอบได้อย่างชัดเจน (ห้ามสับสนหรือคลุมเครือ)
4. เมื่อ Signal เป็น BUY หรือ SELL นักศึกษาสามารถเลือกที่จะ **HOLD** ได้
5. เมื่อ Signal เป็น HOLD จะต้อง **HOLD เท่านั้น**
6. ในแต่ละช่วงเวลาการเทรดจะมี**จำนวน Real Transaction ขั้นต่ำ**ที่ต้องทำให้ครบ ตามที่ได้แจ้งไว้ในคาบเรียนแล้ว

> ระบบนี้เป็นเพียงระบบการเก็บ Log เท่านั้น

---

## ข้อมูลเบื้องต้น

| รายการ | ค่า |
| --- | --- |
| Base URL | `https://goldtrade-logs-api.poonnatuch.workers.dev` |
| รูปแบบข้อมูล | JSON |
| การยืนยันตัวตน | Bearer Token (API Key) |

API นี้ใช้สำหรับบันทึกการตัดสินใจซื้อขายทองคำของแต่ละทีม นักศึกษาแต่ละทีมจะได้รับ **API Key** เฉพาะของทีม ซึ่งจะต้องแนบไปกับทุก request

---

## ขั้นตอนที่ 1 — ตรวจสอบการเชื่อมต่อ

ก่อนเริ่มส่งข้อมูล ให้ทดสอบว่าเชื่อมต่อกับ API ได้ปกติ

**คำสั่ง:**

```bash
curl https://goldtrade-logs-api.poonnatuch.workers.dev/health
```

**ผลลัพธ์ที่คาดหวัง:**

```json
{ "status": "ok" }
```

> หาก curl ยังไม่ได้ติดตั้ง ให้ดูวิธีติดตั้งที่ภาคผนวก ก

---

## ขั้นตอนที่ 2 — เข้าใจโครงสร้าง Request

การส่ง log ต้องใช้ **HTTP POST** ไปที่ `/logs` พร้อมสิ่งต่อไปนี้:

### Header ที่จำเป็น

| Header | ค่า |
| --- | --- |
| `Authorization` | `Bearer <api_key_ของทีม>` |
| `Content-Type` | `application/json` |

### Body (JSON) — ฟิลด์บังคับ

| ฟิลด์ | ประเภท | ค่าที่รับได้ | ตัวอย่าง |
| --- | --- | --- | --- |
| `action` | string | `"BUY"`, `"SELL"`, หรือ `"HOLD"` เท่านั้น | `"BUY"` |
| `price` | string หรือ number | สตริง `"MARKET"` หรือตัวเลขมากกว่า 0 | `"MARKET"` หรือ `2345.50` |
| `reason` | string | ข้อความอธิบายเหตุผล (ห้ามว่าง) | `"RSI oversold signal"` |

> **หมายเหตุ:** ค่าของ `action` ต้องเป็นตัวพิมพ์ใหญ่เสมอ (`BUY` / `SELL` / `HOLD`) หากพิมพ์ผิดจะได้รับ error 400

---

## ขั้นตอนที่ 3 — ส่ง Trade Log

### ตัวอย่างที่ 1: Market Order (ราคาตลาด)

```bash
curl -X POST https://goldtrade-logs-api.poonnatuch.workers.dev/logs \
  -H "Authorization: Bearer <ใส่ API Key ของทีมที่นี่>" \
  -H "Content-Type: application/json" \
  -d '{"action":"BUY","price":"MARKET","reason":"RSI oversold signal detected"}'
```

### ตัวอย่างที่ 2: ระบุราคา

```bash
curl -X POST https://goldtrade-logs-api.poonnatuch.workers.dev/logs \
  -H "Authorization: Bearer <ใส่ API Key ของทีมที่นี่>" \
  -H "Content-Type: application/json" \
  -d '{"action":"SELL","price":2345.50,"reason":"Target price reached, taking profit"}'
```

### ตัวอย่างที่ 3: Hold (ไม่ดำเนินการ)

```bash
curl -X POST https://goldtrade-logs-api.poonnatuch.workers.dev/logs \
  -H "Authorization: Bearer <ใส่ API Key ของทีมที่นี่>" \
  -H "Content-Type: application/json" \
  -d '{"action":"HOLD","price":"MARKET","reason":"Market uncertainty, maintaining current position"}'
```

### ผลลัพธ์เมื่อสำเร็จ (HTTP 201)

```json
{
  "data": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "created_at": 1711900000
  }
}
```

> `created_at` คือ Unix timestamp (วินาที) ของเวลาที่ระบบบันทึก log

---

## ข้อผิดพลาดที่พบบ่อย

| HTTP Status | ความหมาย | วิธีแก้ไข |
| --- | --- | --- |
| `400 Bad Request` | ข้อมูลใน Body ไม่ถูกต้องหรือไม่ครบ | ตรวจสอบว่า `action`, `price`, `reason` ถูกต้องและครบทุกฟิลด์ |
| `401 Unauthorized` | API Key ไม่ถูกต้องหรือไม่ได้ใส่ | ตรวจสอบ header `Authorization: Bearer <key>` ให้ถูกต้อง |
| `500 Internal Server Error` | เกิดข้อผิดพลาดภายในระบบ | ไม่ต้อง retry ทันที ให้รอสักครู่แล้วลองใหม่ |

**รูปแบบของข้อความ error:**

```json
{ "error": "action must be BUY, SELL, or HOLD" }
```

---

## ส่งข้อมูลเพิ่มเติม (Optional Fields)

นอกจากฟิลด์บังคับ 3 ฟิลด์แล้ว สามารถเพิ่มฟิลด์อื่น ๆ ได้ตามต้องการ ระบบจะเก็บทุกฟิลด์ไว้ให้ เช่น:

```bash
curl -X POST https://goldtrade-logs-api.poonnatuch.workers.dev/logs \
  -H "Authorization: Bearer <ใส่ API Key ของทีมที่นี่>" \
  -H "Content-Type: application/json" \
  -d '{
    "action": "BUY",
    "price": "MARKET",
    "reason": "Model signal fired",
    "signal_source": "model_v3",
    "confidence": 0.91
  }'
```

ฟิลด์เพิ่มเติม (เช่น `signal_source`, `confidence`) จะถูกเก็บไว้ในระบบโดยสมบูรณ์

---

## สำหรับผู้ที่ต้องการสร้าง API Documentation เอง

API นี้มี OpenAPI Specification พร้อมให้ดาวน์โหลดได้โดยตรง:

```bash
GET https://goldtrade-logs-api.poonnatuch.workers.dev/openapi.json
```

**คำสั่งดาวน์โหลด:**

```bash
curl https://goldtrade-logs-api.poonnatuch.workers.dev/openapi.json -o openapi.json
```

**วิธีนำไปใช้งาน:**

ไฟล์ `openapi.json` เป็นมาตรฐาน **OpenAPI 3.1** สามารถนำไปเปิดใน tool ต่าง ๆ ได้ทันที:

| Tool | วิธีใช้ |
| --- | --- |
| **Swagger UI** (เว็บ) | ไปที่ [editor.swagger.io](https://editor.swagger.io) → File → Import File → เลือก `openapi.json` |
| **Scalar** (เว็บ) | ไปที่ [scalar.com/open-api-doc-generator](https://scalar.com/open-api-doc-generator) → วาง URL ของไฟล์ |
| **Postman** | Import → OpenAPI → เลือกไฟล์ `openapi.json` → จะได้ Collection พร้อม request ทุกตัว |
| **VS Code** | ติดตั้ง extension "OpenAPI (Swagger) Editor" แล้วเปิดไฟล์ |

---

## ภาคผนวก ก — วิธีติดตั้ง curl

**macOS:**

```bash
# มักจะติดตั้งมาแล้ว ลองพิมพ์
curl --version
```

**Windows:**

curl มาพร้อมกับ Windows 10 เวอร์ชัน 1803 ขึ้นไป ทดสอบได้ใน Command Prompt หรือ PowerShell:

```bash
curl --version
```

หากยังไม่มี ให้ดาวน์โหลดได้ที่ [curl.se/download.html](https://curl.se/download.html)

**Linux (Ubuntu/Debian):**

```bash
sudo apt-get install curl
```

---

## ภาคผนวก ข — ตัวอย่างการส่งข้อมูลโดยใช้ Python

```python
import requests

API_KEY = "ใส่ API Key ของทีมที่นี่"
BASE_URL = "https://goldtrade-logs-api.poonnatuch.workers.dev"

response = requests.post(
    f"{BASE_URL}/logs",
    headers={
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    },
    json={
        "action": "BUY",
        "price": "MARKET",
        "reason": "RSI oversold signal detected",
    },
)

print(response.status_code)  # 201
print(response.json())       # {"data": {"id": "...", "created_at": 1711900000}}
```

ติดตั้ง library ด้วย:

```bash
pip install requests
```
