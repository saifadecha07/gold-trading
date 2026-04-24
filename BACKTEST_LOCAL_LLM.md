# Backtest with Local LLM (Ollama)

รัน backtest ระบบ Gold Trading โดยใช้ Local LLM แทน Gemini Cloud API

---

## Requirements

- Python 3.10+
- [Ollama](https://ollama.com) ติดตั้งแล้ว
- GPU แนะนำ RTX 3050 6GB ขึ้นไป (CPU ได้แต่ช้ามาก)
- ไฟล์ DB ครบทั้ง 3:
  - `macro_history.db`
  - `indicator_history.db`
  - `new_history.db`

---

## 1. ติดตั้ง Ollama

```bash
# Windows: ดาวน์โหลดจาก https://ollama.com/download
# macOS / Linux:
curl -fsSL https://ollama.com/install.sh | sh
```

---

## 2. ดาวน์โหลด Model

แนะนำ **qwen2.5:7b** — JSON ดี reasoning ดี ใช้ VRAM ~4.5GB

```bash
ollama pull qwen2.5:7b
```

ทางเลือกถ้า VRAM น้อย:

```bash
ollama pull llama3.2:3b    # ~2.2GB VRAM
ollama pull phi3.5:3.8b    # ~2.5GB VRAM
```

---

## 3. แก้ `backtest_engine.py`

แทนที่ฟังก์ชัน `_call_llm` ด้วยโค้ดด้านล่าง:

```python
import requests  # เพิ่มที่ imports บนสุด

OLLAMA_URL   = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:7b"   # เปลี่ยนตาม model ที่ pull มา

def _call_llm(full_prompt: str) -> dict:
    resp = requests.post(
        OLLAMA_URL,
        json={"model": OLLAMA_MODEL, "prompt": full_prompt, "stream": False},
        timeout=180,
    )
    resp.raise_for_status()
    raw = resp.json()["response"].strip()
    match = re.search(r'```(?:json)?\s*([\s\S]*?)```', raw)
    if match:
        raw = match.group(1).strip()
    return json.loads(raw)
```

---

## 4. รัน Ollama Server

เปิด terminal แยก แล้วรัน:

```bash
ollama serve
```

ตรวจว่า server ทำงานอยู่:

```bash
curl http://localhost:11434/api/tags
```

---

## 5. รัน Backtest

```bash
python backtest_engine.py
```

ผลลัพธ์จะ print ทีละ candle:

```
[2026-01-15 08:00:00] score=+5 | regime=TRENDING | LLM=BUY conf=0.82 | #3 | EMA cross + DXY falling...
```

และ summary เมื่อเสร็จ:

```
====================================================
BACKTEST RESULTS  [qwen2.5:7b]
  LLM calls   : 312
  Trades      : 47
  Win rate    : 61.7%
  Total P&L   : +23.4500 XAU
  Sharpe      : 1.234
  Max drawdown: -8.2100 XAU
====================================================
trades saved → backtest_trades.csv
```

---

## 6. ผลลัพธ์

| ไฟล์ | เนื้อหา |
|---|---|
| `backtest_trades.csv` | ทุก trade (entry/exit/PnL/confidence/reasoning) |
| terminal log | real-time ทุก LLM call |

---

## ประเมินเวลา (RTX 3050 6GB)

| Model | เวลา/call | Test ~2,500 calls |
|---|---|---|
| qwen2.5:7b | ~4–6 วินาที | **3–4 ชั่วโมง** |
| llama3.2:3b | ~2–3 วินาที | **1.5–2 ชั่วโมง** |
| phi3.5:3.8b | ~2–3 วินาที | **1.5–2 ชั่วโมง** |

> LLM ถูกเรียกทุก candle 30m ที่ไม่มี position เปิดอยู่ในช่วง test (ม.ค.–เม.ย. 69)

---

## Prompt Architecture

```
backtest_prompts.py          backtest_engine.py
─────────────────            ──────────────────
SYSTEM_PROMPT           →    กฎการให้คะแนน + roles
build_train_prompt()    →    8 ตัวอย่างจากปี 2025 (few-shot)
build_test_prompt()     →    candle ปัจจุบัน 1 แท่ง
                              ↓
                         ส่งรวม → Local LLM
                              ↓
                         JSON: {action, confidence_score, score_breakdown, reasoning}
```

Train examples ถูกสร้างอัตโนมัติจากข้อมูล 2025 โดยเลือก candle ที่:
- `|score| >= 4` (signal ชัดเจน)
- ดู 20 candle ถัดไปว่า hit TP หรือ SL → label WIN/LOSS

---

## Troubleshooting

**JSON parse error** — model ตอบ format ผิด → ลอง model ใหญ่กว่า หรือเพิ่ม `"format": "json"` ใน request body

**VRAM OOM** — ลด model size หรือปิด application อื่นที่ใช้ GPU

**Ollama timeout** — เพิ่ม `timeout=300` ใน `requests.post()`
