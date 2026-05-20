# Gold Trading Dashboard

A web-based gold (XAU/USD) trading dashboard powered by AI, combining real-time financial data, technical analysis, and Gemini AI-generated trading signals.

---

## Tech Stack

### Backend
| Technology | Purpose |
|---|---|
| **Python** | Primary backend language |
| **Flask** | Web framework & REST API |
| **Flask-CORS** | Cross-Origin Resource Sharing |
| **APScheduler** | Background task scheduling (hourly agent runs) |
| **python-dotenv** | Environment variable management |

### Data & Analytics
| Technology | Purpose |
|---|---|
| **yfinance** | Gold futures (GC=F) & macro indicator data (DXY, VIX, TNX, USD/THB) |
| **Pandas** | Data manipulation & time-series analysis |
| **NumPy** | Numerical computation for technical indicators |
| **Requests** | HTTP client for external news APIs |

### AI / Machine Learning
| Technology | Purpose |
|---|---|
| **Google Generative AI (`google-genai`)** | Gemini API for LLM-based trading signal generation |

### Database
| Technology | Purpose |
|---|---|
| **SQLite3** | Local embedded database (development) |
| **PostgreSQL** + **psycopg2-binary** | Production database (optional) |

### Frontend
| Technology | Purpose |
|---|---|
| **HTML5 / CSS3 / Vanilla JavaScript** | Single-page dashboard UI |
| **Chart.js** (v4.4.4) | Interactive price charts & visualizations |

### External APIs
| API | Purpose |
|---|---|
| **Yahoo Finance** | Price data & market news |
| **Finnhub API** | Market news aggregation |
| **Alpha Vantage API** | Market data & news |

### Deployment
| Technology | Purpose |
|---|---|
| **Docker** | Containerization (`Dockerfile` + `docker-compose.yml`) |
| **Railway.app** | Cloud hosting platform |
| **Nixpacks** | Build system (via `railway.json`) |

---

## Docker

### รันด้วย Docker Compose (แนะนำ)

```bash
# 1. คัดลอก env vars
cp .env.example .env   # แล้วใส่ API keys

# 2. Build & รัน
docker compose up -d --build

# เปิด dashboard ที่
# http://localhost:5000
```

### คำสั่งอื่น ๆ

```bash
# ดู logs
docker compose logs -f app

# หยุด
docker compose down

# หยุด + ลบ volumes (ล้าง DB ด้วย)
docker compose down -v
```

### Environment Variables

สร้างไฟล์ `.env` จาก template นี้ก่อนรัน:

```env
GEMINI_API_KEY=your_gemini_api_key
FINNHUB_API_KEY=your_finnhub_api_key
ALPHA_VANTAGE_API_KEY=your_alpha_vantage_api_key
TRADE_LOG_API_KEY=your_team_trade_log_api_key
TRADE_LOG_BASE_URL=https://goldtrade-logs-api.poonnatuch.workers.dev

# Optional: ถ้าจะใช้ PostgreSQL แทน SQLite
# DATABASE_URL=postgresql://gold:gold@db:5432/gold_db
```

> **หมายเหตุ:** ค่าเริ่มต้นใช้ **SQLite** (เก็บใน Docker volume `/data`) ไม่ต้องตั้งค่า PostgreSQL ก็ใช้งานได้เลย
> หากต้องส่งงานตาม `student-guide.md` ต้องตั้ง `TRADE_LOG_API_KEY` ด้วย เพราะระบบจะส่งทุก signal ไปยัง Trade Log API กลางผ่าน `POST /logs`

---

## Technical Indicators
- RSI (14-period)
- EMA (14 & 30 period)
- MACD
- Bollinger Bands (20-period)
- ATR (Average True Range)
- Fibonacci Retracement
- Rate of Change (ROC)
- Spread Analysis
.....
