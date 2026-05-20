# Gold Trading System — Architecture

## System Overview

AI-powered Thai gold trading system. Fetches market data every 30 min → computes signal score → Gemini LLM validates → sends Telegram alert.

---

## Clean Architecture Layers

```
┌─────────────────────────────────────────────────────────────┐
│                     INTERFACE LAYER                         │
│   Flask REST API (routes.py)  │  APScheduler (job_scheduler)│
└──────────────────────┬──────────────────────────────────────┘
                       │ calls
┌──────────────────────▼──────────────────────────────────────┐
│                    USE CASES LAYER                          │
│  GenerateTradingSignal │ ValidateTradeDecision              │
│  FetchMarketData       │ FetchNews                          │
└──────────────────────┬──────────────────────────────────────┘
                       │ calls
┌──────────────────────▼──────────────────────────────────────┐
│                     DOMAIN LAYER                            │
│  Entities  │  Value Objects  │  Services  │  Repositories  │
│  (pure Python, zero external dependencies)                  │
└──────────────────────┬──────────────────────────────────────┘
                       │ implemented by
┌──────────────────────▼──────────────────────────────────────┐
│                 INFRASTRUCTURE LAYER                        │
│  Database (SQLite/Postgres) │ External APIs │ Telegram      │
└─────────────────────────────────────────────────────────────┘
```

---

## Folder Structure

```
gold-trading/
│
├── app.py                          ← Entry point (13 lines only)
│
├── gold_trading/
│   │
│   ├── config/
│   │   └── settings.py             ← All env vars in one place
│   │
│   ├── domain/                     ← Pure business rules, no I/O
│   │   ├── entities/
│   │   │   ├── trade.py            ← Trade (action, SL, TP, confidence)
│   │   │   ├── portfolio.py        ← Portfolio (cash, gold_weight, avg_cost)
│   │   │   ├── session.py          ← TradingSession + EmergencyLevel enum
│   │   │   ├── signal.py           ← Signal (score, python_signal)
│   │   │   └── news_item.py        ← NewsItem value object
│   │   │
│   │   ├── value_objects/
│   │   │   ├── gold_price.py       ← GoldPrice (buy, sell, spread)
│   │   │   ├── technical_indicators.py ← RSI, EMA, MACD, BB, ATR, ...
│   │   │   └── macro_data.py       ← DXY, VIX, US10Y, USD/THB
│   │   │
│   │   ├── repositories/           ← Abstract interfaces (ports)
│   │   │   ├── trade_repository.py
│   │   │   ├── transaction_repository.py
│   │   │   ├── portfolio_repository.py
│   │   │   └── news_cache_repository.py
│   │   │
│   │   └── services/               ← Pure domain logic, unit-testable
│   │       ├── session_service.py  ← get_current_session(), emergency logic
│   │       ├── signal_scoring.py   ← derive_signal() — score from indicators
│   │       └── sl_tp_calculator.py ← compute_sl_tp(), round-number adjust
│   │
│   ├── use_cases/                  ← Orchestration, deps injected via __init__
│   │   ├── generate_trading_signal.py  ← run_agent() pipeline
│   │   ├── validate_trade_decision.py  ← risk rules validation
│   │   ├── fetch_market_data.py        ← parallel data fetch
│   │   └── fetch_news.py               ← news with 2-layer cache
│   │
│   ├── infrastructure/             ← Concrete implementations
│   │   ├── legacy_agent.py         ← Full trading logic (migration source)
│   │   ├── database/
│   │   │   ├── connection.py       ← SQLite / Postgres factory + init
│   │   │   └── trade_repo_impl.py  ← ITradeRepository implementation
│   │   ├── external/
│   │   │   ├── hua_seng_heng.py    ← Thai gold price API (96.5%)
│   │   │   ├── twelve_data.py      ← XAU/USD indicators (rate-limited)
│   │   │   └── gemini_client.py    ← LLM call + JSON parse + retry
│   │   └── messaging/
│   │       └── telegram.py         ← Trade alert notifications
│   │
│   └── interface/
│       ├── api/
│       │   └── routes.py           ← All Flask routes (thin, no business logic)
│       └── scheduler/
│           └── job_scheduler.py    ← APScheduler wiring
│
├── index.html                      ← Frontend dashboard
├── Dockerfile / docker-compose.yml / railway.json
└── requirements.txt
```

---

## Signal Generation Pipeline

```
Every 30 minutes (APScheduler)
         │
         ▼
┌─────────────────┐
│  Fetch Data     │  parallel threads
│  ─────────────  │  ├─ Hua Seng Heng  →  GoldPrice (buy/sell/spread)
│  TwelveData ×7  │  ├─ TwelveData     →  TechnicalIndicators (30m, 5m)
│  yfinance ×4    │  ├─ yfinance        →  MacroData (DXY, VIX, US10Y, THB)
│  Yahoo RSS      │  └─ Yahoo+Finnhub  →  News (cached 30-60 min)
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Session Check  │  get_current_session(now)
│  ─────────────  │  → Asia 06:00-11:59  emergency 07:00-08:00
│  domain service │  → Europe 12:00-17:59 emergency 17:00-17:59
│                 │  → US 18:00-01:59    emergency: last 60 min
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Score Signal   │  derive_signal()  — pure function
│  ─────────────  │  RSI ±2 | EMA ±1 | MACD ±1.8 (US) | BB ±1
│  domain service │  ROC ±1 | DXY ±1 | News ±2
│                 │  score ≥ threshold → BUY / ≤ -threshold → SELL
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Risk Guards    │  before LLM call
│  ─────────────  │  ├─ Daily loss limit (cash × RISK% × 2)
│  use case       │  ├─ Session loss limit (cash × RISK%)
│                 │  ├─ SL cooldown (60 min after SL hit)
│                 │  └─ Late-session guard (quota met + < 10 min)
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Gemini LLM     │  Veto or Confirm only
│  ─────────────  │  → Input: pre-computed score + all market context
│  infrastructure │  → Output: BUY / SELL / HOLD + reasoning
│                 │  Model: gemini-3-flash (fallback: gemini-2.5-flash)
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Validate +     │  validate_trade_decision()
│  Override       │  ├─ Schema check
│  ─────────────  │  ├─ Spread limit (≤ 125 THB)
│  use case       │  ├─ No SELL without position
│                 │  ├─ No double-BUY if losing
│                 │  ├─ ATR-based SL/TP (session multiplier)
│                 │  └─ ATR-based position sizing
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Emergency      │  if quota not met + in emergency window
│  Override       │  SOFT  → force if score ≥ 1
│  ─────────────  │  HARD  → force trade
│  use case       │  FINAL → force close position
└────────┬────────┘
         │
         ▼
    Save to DB  +  Telegram Alert
```

---

## Session Schedule (Thai Time)

| Session  | Time            | Emergency Window     | Type           |
| -------- | --------------- | -------------------- | -------------- |
| Asia     | 06:00 – 11:59   | 07:00 – 08:00        | front-loaded   |
| Europe   | 12:00 – 17:59   | 17:00 – 17:59        | front-loaded   |
| US       | 18:00 – 01:59+1 | last 60 min (≈00:59) | end-of-session |
| Saturday | 09:30 – 17:30   | 13:00 – 14:00        | front-loaded   |
| Sunday   | 09:30 – 17:30   | 13:00 – 14:00        | front-loaded   |

Emergency phases (within window):

- **Soft**: 30–60 min remaining — force if score ≥ 1
- **Hard**: 10–30 min remaining — force trade
- **Final**: < 10 min remaining — force close position, no new BUY

---

## Score Weights by Session

| Indicator | Asia | Europe | US   | Weekend |
| --------- | ---- | ------ | ---- | ------- |
| RSI       | ×1.0 | ×1.0   | ×1.0 | ×1.5    |
| MACD Hist | ×1.0 | ×1.0   | ×1.8 | ×1.0    |
| EMA Cross | ±1   | ±1     | ±1   | ±1      |
| BB touch  | ±1   | ±1     | ±1   | ±1      |
| ROC       | ±1   | ±1     | ±1   | ±1      |
| DXY ROC   | ±1   | ±1     | ±1   | ±1      |
| News      | ±2   | ±2     | ±2   | ±2      |

Score threshold:

- **Phase 1 (Alpha)**: Asia/Europe 5, US 8, Weekend 4
- **Phase 2 (Quota)**: Asia/Europe 3, US 6, Weekend 3

---

## Risk Management Rules

| Rule                   | Value                       |
| ---------------------- | --------------------------- |
| Min trade amount       | 1,000 THB                   |
| Risk per trade         | 3% of cash                  |
| Daily loss limit       | cash × 3% × 2 (min 150 THB) |
| Session loss limit     | cash × 3% (min 50 THB)      |
| SL cooldown after hit  | 60 min                      |
| Spread limit           | 125 THB                     |
| Min SL distance        | 150 THB                     |
| Min TP distance        | 200 THB                     |
| Trailing stop          | 50% of TP distance          |
| SL round-number buffer | ±20 THB → shift 30 THB      |

---

## Tech Stack

| Component     | Technology                                                       |
| ------------- | ---------------------------------------------------------------- |
| Language      | Python 3.11                                                      |
| Web Framework | Flask + Flask-CORS                                               |
| Scheduler     | APScheduler                                                      |
| Database      | SQLite (local) / PostgreSQL (Railway)                            |
| LLM           | Google Gemini 3 Flash (trading) + 2.5 Flash (fallback/sentiment) |
| Market Data   | Twelve Data API (indicators), yfinance (macro)                   |
| Gold Price    | Hua Seng Heng API (96.5%)                                        |
| News          | Yahoo Finance RSS + Finnhub                                      |
| Notifications | Telegram Bot API                                                 |
| Deployment    | Railway (Docker)                                                 |
| Architecture  | Clean Architecture + DDD                                         |

..
