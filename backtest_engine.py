"""
backtest_engine.py
------------------
Backtest engine สำหรับ gold trading system
ใช้ prompt templates จาก backtest_prompts.py ส่งให้ LLM ตัดสิน BUY/SELL/HOLD

TRAIN : ม.ค. 68 – ธ.ค. 68 (2025)  → few-shot examples
TEST  : ม.ค. 69 – เม.ย. 69 (2026)  → LLM ตัดสินทีละแท่ง

Backend:
  LLM_BACKEND=ollama  (default) → ใช้ Ollama local
  LLM_BACKEND=gemini            → ใช้ Gemini API

รัน: python backtest_engine.py
"""

import bisect
import csv
import dataclasses
import json
import math
import os
import re
import requests
import sqlite3
from dataclasses import dataclass, field
from typing import Optional

from backtest_prompts import SYSTEM_PROMPT, build_train_prompt, build_test_prompt

# ─── Config ───────────────────────────────────────────────────────────────────

MACRO_DB     = "macro_history.db"
INDICATOR_DB = "indicator_history.db"
NEWS_DB      = "new_history.db"

# LLM backend: "ollama" หรือ "gemini"
LLM_BACKEND    = os.getenv("LLM_BACKEND", "ollama").lower()

# Ollama
OLLAMA_URL     = os.getenv("OLLAMA_URL",   "http://localhost:11434/api/generate")
OLLAMA_MODEL   = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

# Gemini (ใช้เมื่อ LLM_BACKEND=gemini)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL   = os.getenv("GEMINI_BACKTEST_MODEL",   "gemini-2.5-flash")
THINKING_LEVEL = os.getenv("GEMINI_BACKTEST_THINKING", "low")

SL_ATR_MULT  = 1.0
TP_ATR_MULT  = 1.5
ATR_PERIOD   = 14

TRAIN_START = "2025-01-01"
TRAIN_END   = "2025-12-31"
TEST_START  = "2026-01-01"
TEST_END    = "2026-04-30"

N_TRAIN_EXAMPLES  = 8
LOOKAHEAD_CANDLES = 20   # สำหรับ label correct_action ใน train examples


# ─── DB Loading ───────────────────────────────────────────────────────────────

def _load_indicators() -> list[dict]:
    """โหลด ohlcv_30m แปลง column ให้ตรงกับชื่อที่ใช้ภายใน"""
    conn = sqlite3.connect(INDICATOR_DB)
    rows = conn.execute(
        "SELECT datetime, open, high, low, close, volume, "
        "ema14, ema30, macd_hist, rsi, bb_upper, bb_lower "
        "FROM ohlcv_30m ORDER BY datetime ASC"
    ).fetchall()
    conn.close()
    return [
        {
            "timestamp":      r[0],
            "Open":           r[1],
            "High":           r[2],
            "Low":            r[3],
            "Close":          r[4],
            "Volume":         r[5],
            "EMA_14":         r[6],
            "EMA_30":         r[7],
            "MACD_Histogram": r[8],
            "RSI":            r[9],
            "BB_Upper":       r[10],
            "BB_Lower":       r[11],
        }
        for r in rows
    ]


def _load_macro_index() -> tuple[list[str], list[dict]]:
    """โหลด macro ทั้งหมดเข้า memory — lookup ด้วย bisect"""
    conn = sqlite3.connect(MACRO_DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT timestamp, DXY, ROC_DXY, VIX, US_10Y_Yield, USD_THB, ROC_USD_THB "
        "FROM macro_history ORDER BY timestamp ASC"
    ).fetchall()
    conn.close()
    timestamps = [r["timestamp"] for r in rows]
    data = [dict(r) for r in rows]
    return timestamps, data


def _load_news_index() -> tuple[list[str], list[float]]:
    """โหลด news ทั้งหมดเข้า memory — sorted by clean_date"""
    try:
        conn = sqlite3.connect(NEWS_DB)
        rows = conn.execute(
            "SELECT clean_date, score FROM news ORDER BY clean_date ASC"
        ).fetchall()
        conn.close()
        dates  = [r[0] for r in rows]
        scores = [float(r[1]) if r[1] is not None else 0.0 for r in rows]
        return dates, scores
    except Exception:
        return [], []


# ─── In-memory lookups ─────────────────────────────────────────────────────────

def _lookup_macro(ts: str, mac_ts: list[str], mac_data: list[dict]) -> dict:
    idx = bisect.bisect_right(mac_ts, ts) - 1
    return mac_data[idx] if idx >= 0 else {}


def _lookup_news(ts: str, news_dates: list[str], news_scores: list[float]) -> int:
    date_only = ts[:10]
    idx = bisect.bisect_right(news_dates, date_only) - 1
    if idx < 0:
        return 0
    start = max(0, idx - 9)
    total = sum(round(s) for s in news_scores[start:idx + 1])
    return max(-2, min(2, total))


# ─── ATR calculation ──────────────────────────────────────────────────────────

def _add_atr(candles: list[dict]) -> None:
    """คำนวณ ATR14 แบบ Wilder's smoothing แล้วใส่ใน candle dict in-place"""
    prev_atr: Optional[float] = None
    for i, c in enumerate(candles):
        if i == 0:
            c["ATR_14"] = c["High"] - c["Low"]
            prev_atr = c["ATR_14"]
            continue
        hi, lo, pc = c["High"], c["Low"], candles[i - 1]["Close"]
        tr = max(hi - lo, abs(hi - pc), abs(lo - pc))
        if i < ATR_PERIOD:
            atr = tr
        else:
            atr = (prev_atr * (ATR_PERIOD - 1) + tr) / ATR_PERIOD
        c["ATR_14"] = round(atr, 4)
        prev_atr = atr


# ─── Regime detection ─────────────────────────────────────────────────────────

def _detect_regime(candle: dict) -> str:
    """TRENDING ถ้า |EMA14 - EMA30| / close > 0.3%  มิฉะนั้น RANGING"""
    spread = abs(candle["EMA_14"] - candle["EMA_30"]) / candle["Close"]
    return "TRENDING" if spread > 0.003 else "RANGING"


# ─── Rule-based score (derived_score ส่งเป็น cross-check ให้ LLM) ─────────────

def _score(candle: dict, macro: dict, news_score: int = 0) -> int:
    s = 0

    s += 2 if candle["EMA_14"] > candle["EMA_30"] else -2
    s += 2 if candle["MACD_Histogram"] > 0 else -2

    rsi = candle["RSI"]
    if rsi > 70:   s -= 3
    elif rsi < 30: s += 3
    elif rsi > 60: s -= 1
    elif rsi < 40: s += 1

    bb_u = candle.get("BB_Upper") or 0
    bb_l = candle.get("BB_Lower") or 0
    px   = candle["Close"]
    if bb_u and bb_l:
        if px <= bb_l: s += 1
        elif px >= bb_u: s -= 1

    roc_dxy = macro.get("ROC_DXY")
    if isinstance(roc_dxy, (int, float)): s += 2 if roc_dxy < 0 else -2

    roc_thb = macro.get("ROC_USD_THB")
    if isinstance(roc_thb, (int, float)): s += 1 if roc_thb > 0 else -1

    vix = macro.get("VIX")
    if isinstance(vix, (int, float)):
        if vix > 20:   s += 1
        elif vix < 15: s -= 1

    s += max(-2, min(2, news_score))
    return s


# ─── Train example builder ────────────────────────────────────────────────────

def _build_train_examples(
    candles:     list[dict],
    mac_ts:      list[str],
    mac_data:    list[dict],
    news_dates:  list[str],
    news_scores: list[float],
) -> list[dict]:
    """
    เลือก candle ในช่วง TRAIN ที่ |score| >= 4 แล้วดู lookahead
    เพื่อ label correct_action + outcome (WIN/LOSS/NEUTRAL)
    """
    train = [c for c in candles if TRAIN_START <= c["timestamp"] <= TRAIN_END]
    candidates: list[dict] = []

    for i, c in enumerate(train):
        macro = _lookup_macro(c["timestamp"], mac_ts, mac_data)
        ns    = _lookup_news(c["timestamp"], news_dates, news_scores)
        s     = _score(c, macro, ns)
        if abs(s) < 4:
            continue

        atr    = c.get("ATR_14") or c["Close"] * 0.001
        action = "BUY" if s >= 4 else "SELL"

        outcome = "NEUTRAL"
        for future in train[i + 1: i + 1 + LOOKAHEAD_CANDLES]:
            if action == "BUY":
                if future["High"] >= c["Close"] + atr * TP_ATR_MULT:
                    outcome = "WIN"; break
                if future["Low"] <= c["Close"] - atr * SL_ATR_MULT:
                    outcome = "LOSS"; break
            else:
                if future["Low"] <= c["Close"] - atr * TP_ATR_MULT:
                    outcome = "WIN"; break
                if future["High"] >= c["Close"] + atr * SL_ATR_MULT:
                    outcome = "LOSS"; break

        tp_hit = f"TP hit within {LOOKAHEAD_CANDLES} candles" if outcome == "WIN" else (
                 f"SL hit within {LOOKAHEAD_CANDLES} candles" if outcome == "LOSS" else "no clear exit")

        candidates.append({
            "t_index":        i,
            "close":          c["Close"],
            "ema14":          c["EMA_14"],
            "ema30":          c["EMA_30"],
            "macd_hist":      c["MACD_Histogram"],
            "rsi":            c["RSI"],
            "bb_upper":       c.get("BB_Upper") or 0.0,
            "bb_lower":       c.get("BB_Lower") or 0.0,
            "atr":            round(atr, 4),
            "regime":         _detect_regime(c),
            "dxy_roc":        macro.get("ROC_DXY") or 0.0,
            "usdthb_roc":     macro.get("ROC_USD_THB") or 0.0,
            "vix":            macro.get("VIX") or 0.0,
            "news_score":     ns,
            "score":          s,
            "correct_action": action,
            "outcome":        outcome,
            "reasoning":      f"score={s:+d} regime={_detect_regime(c)} {tp_hit}",
        })

    wins   = [e for e in candidates if e["outcome"] == "WIN"][:max(N_TRAIN_EXAMPLES - 2, 4)]
    losses = [e for e in candidates if e["outcome"] == "LOSS"][:2]
    result = (wins + losses)[:N_TRAIN_EXAMPLES]
    print(f"  Train examples: {len(result)} (WIN={len([e for e in result if e['outcome']=='WIN'])}, "
          f"LOSS={len([e for e in result if e['outcome']=='LOSS'])})")
    return result


# ─── LLM call ─────────────────────────────────────────────────────────────────

def _parse_json(raw: str) -> dict:
    raw = raw.strip()
    match = re.search(r'```(?:json)?\s*([\s\S]*?)```', raw)
    if match:
        raw = match.group(1).strip()
    return json.loads(raw)


def _call_llm(full_prompt: str) -> dict:
    """ยิง LLM ตาม LLM_BACKEND (ollama/gemini) → parse JSON"""
    if LLM_BACKEND == "gemini":
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=GEMINI_API_KEY)
        resp   = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=full_prompt,
            config=types.GenerateContentConfig(
                temperature=0,
                thinking_config=types.ThinkingConfig(thinking_level=THINKING_LEVEL),
                http_options=types.HttpOptions(timeout=120000),
            ),
        )
        return _parse_json(resp.text or "")

    # Ollama (default)
    resp = requests.post(
        OLLAMA_URL,
        json={"model": OLLAMA_MODEL, "prompt": full_prompt, "stream": False},
        timeout=180,
    )
    resp.raise_for_status()
    return _parse_json(resp.json()["response"])


# ─── Trade data structures ────────────────────────────────────────────────────

@dataclass
class OpenTrade:
    entry_ts:    str
    direction:   str
    entry_price: float
    sl:          float
    tp:          float
    score:       int
    confidence:  float = 0.0


@dataclass
class ClosedTrade:
    entry_ts:      str
    exit_ts:       str
    direction:     str
    entry_price:   float
    exit_price:    float
    sl:            float
    tp:            float
    score:         int
    confidence:    float
    result:        str
    pnl_usd:       float
    llm_reasoning: str = ""


# ─── Trade helpers ────────────────────────────────────────────────────────────

def _open_trade(
    candle:     dict,
    direction:  str,
    score:      int,
    confidence: float,
    sl_mult:    float,
    tp_mult:    float,
) -> OpenTrade:
    price = candle["Close"]
    atr   = candle.get("ATR_14") or price * 0.001
    if direction == "BUY":
        sl, tp = price - atr * sl_mult, price + atr * tp_mult
    else:
        sl, tp = price + atr * sl_mult, price - atr * tp_mult
    return OpenTrade(
        entry_ts=candle["timestamp"], direction=direction,
        entry_price=price, sl=sl, tp=tp, score=score, confidence=confidence,
    )


def _check_exit(trade: OpenTrade, candle: dict) -> Optional[ClosedTrade]:
    hi, lo, ts = candle["High"], candle["Low"], candle["timestamp"]
    if trade.direction == "BUY":
        if lo <= trade.sl:
            exit_px, result, pnl = trade.sl, "LOSS", trade.sl - trade.entry_price
        elif hi >= trade.tp:
            exit_px, result, pnl = trade.tp, "WIN",  trade.tp - trade.entry_price
        else:
            return None
    else:
        if hi >= trade.sl:
            exit_px, result, pnl = trade.sl, "LOSS", trade.entry_price - trade.sl
        elif lo <= trade.tp:
            exit_px, result, pnl = trade.tp, "WIN",  trade.entry_price - trade.tp
        else:
            return None
    return ClosedTrade(
        entry_ts=trade.entry_ts, exit_ts=ts, direction=trade.direction,
        entry_price=trade.entry_price, exit_price=exit_px,
        sl=trade.sl, tp=trade.tp, score=trade.score, confidence=trade.confidence,
        result=result, pnl_usd=round(pnl, 4),
    )


# ─── Metrics ──────────────────────────────────────────────────────────────────

def _metrics(trades: list[ClosedTrade]) -> dict:
    if not trades:
        return {"trades": 0}
    pnls  = [t.pnl_usd for t in trades]
    wins  = [t for t in trades if t.result == "WIN"]
    n     = len(pnls)
    mu    = sum(pnls) / n
    sigma = math.sqrt(sum((p - mu) ** 2 for p in pnls) / max(n - 1, 1))
    sharpe = (mu / sigma * math.sqrt(48 * 252)) if sigma > 0 else 0.0
    equity = peak = max_dd = 0.0
    for p in pnls:
        equity += p
        peak    = max(peak, equity)
        max_dd  = min(max_dd, equity - peak)
    return {
        "trades":       n,
        "wins":         len(wins),
        "losses":       n - len(wins),
        "win_rate":     round(len(wins) / n * 100, 1),
        "total_pnl":    round(sum(pnls), 4),
        "avg_pnl":      round(mu, 4),
        "sharpe":       round(sharpe, 3),
        "max_drawdown": round(max_dd, 4),
    }


# ─── Main run ─────────────────────────────────────────────────────────────────

def run(
    sl_mult:    float = SL_ATR_MULT,
    tp_mult:    float = TP_ATR_MULT,
    blind_mode: bool  = True,
    export_csv: bool  = True,
) -> dict:
    if LLM_BACKEND == "gemini" and not GEMINI_API_KEY:
        raise EnvironmentError("GEMINI_API_KEY not set")
    print(f"LLM backend: {LLM_BACKEND} | model: {OLLAMA_MODEL if LLM_BACKEND == 'ollama' else GEMINI_MODEL}")

    print("Loading indicators...", flush=True)
    candles = _load_indicators()
    _add_atr(candles)
    print(f"  {len(candles):,} candles | ATR14 calculated")

    print("Loading macro & news index...", flush=True)
    mac_ts, mac_data       = _load_macro_index()
    news_dates, news_scores = _load_news_index()
    print(f"  macro={len(mac_ts):,} rows | news={len(news_dates):,} rows")

    print("Building train examples from 2025...", flush=True)
    train_examples = _build_train_examples(candles, mac_ts, mac_data, news_dates, news_scores)
    train_prompt   = build_train_prompt(train_examples)

    test_candles = [c for c in candles if TEST_START <= c["timestamp"] <= TEST_END]
    print(f"Test period: {len(test_candles):,} candles ({TEST_START} – {TEST_END})")
    print(f"LLM model: {GEMINI_MODEL} | thinking: {THINKING_LEVEL}\n")

    open_trade: Optional[OpenTrade] = None
    closed: list[ClosedTrade]       = []
    llm_calls = 0

    for i, candle in enumerate(test_candles):
        ts = candle["timestamp"]

        # ตรวจ exit ก่อน
        if open_trade:
            result = _check_exit(open_trade, candle)
            if result:
                closed.append(result)
                open_trade = None

        if open_trade:
            continue

        macro      = _lookup_macro(ts, mac_ts, mac_data)
        news_score = _lookup_news(ts, news_dates, news_scores)
        if not macro:
            continue

        try:
            derived = _score(candle, macro, news_score)
            regime  = _detect_regime(candle)
            atr     = candle.get("ATR_14") or candle["Close"] * 0.001

            full_prompt = "\n\n".join([
                SYSTEM_PROMPT,
                train_prompt,
                build_test_prompt(
                    t_index       = i,
                    close         = candle["Close"],
                    ema14         = candle["EMA_14"],
                    ema30         = candle["EMA_30"],
                    macd_hist     = candle["MACD_Histogram"],
                    rsi           = candle["RSI"],
                    bb_upper      = candle.get("BB_Upper") or 0.0,
                    bb_lower      = candle.get("BB_Lower") or 0.0,
                    atr           = atr,
                    regime        = regime,
                    dxy_roc       = macro.get("ROC_DXY") or 0.0,
                    usdthb_roc    = macro.get("ROC_USD_THB") or 0.0,
                    vix           = macro.get("VIX") or 0.0,
                    news_score    = news_score,
                    derived_score = derived,
                    blind_mode    = blind_mode,
                ),
            ])

            llm_result = _call_llm(full_prompt)
            llm_calls += 1
            action     = llm_result.get("action", "HOLD").upper()
            confidence = float(llm_result.get("confidence_score", 0.5))
            reasoning  = llm_result.get("reasoning", "")

            print(f"[{ts}] score={derived:+d} | regime={regime} | LLM={action} conf={confidence:.2f} | #{llm_calls} | {reasoning[:60]}")

            if action in ("BUY", "SELL"):
                open_trade = _open_trade(candle, action, derived, confidence, sl_mult, tp_mult)

        except Exception as e:
            print(f"[{ts}] ERROR: {e}")
            continue

    # ปิด trade ค้างสิ้นสุด
    if open_trade and test_candles:
        last = test_candles[-1]
        pnl  = ((last["Close"] - open_trade.entry_price)
                if open_trade.direction == "BUY"
                else (open_trade.entry_price - last["Close"]))
        closed.append(ClosedTrade(
            entry_ts=open_trade.entry_ts, exit_ts=last["timestamp"],
            direction=open_trade.direction, entry_price=open_trade.entry_price,
            exit_price=last["Close"], sl=open_trade.sl, tp=open_trade.tp,
            score=open_trade.score, confidence=open_trade.confidence,
            result="TIMEOUT", pnl_usd=round(pnl, 4),
        ))

    m = _metrics(closed)

    print(f"\n{'='*52}")
    active_model = OLLAMA_MODEL if LLM_BACKEND == "ollama" else GEMINI_MODEL
    print(f"BACKTEST RESULTS  [{LLM_BACKEND.upper()} / {active_model}]")
    print(f"  LLM calls   : {llm_calls:,}")
    print(f"  Trades      : {m.get('trades', 0)}")
    print(f"  Win rate    : {m.get('win_rate', 0)}%")
    print(f"  Total P&L   : {m.get('total_pnl', 0)} XAU")
    print(f"  Avg P&L     : {m.get('avg_pnl', 0)} XAU")
    print(f"  Sharpe      : {m.get('sharpe', 0)}")
    print(f"  Max drawdown: {m.get('max_drawdown', 0)} XAU")
    print(f"{'='*52}")

    if export_csv and closed:
        with open("backtest_trades.csv", "w", newline="", encoding="utf-8") as f:
            fields = [fld.name for fld in dataclasses.fields(ClosedTrade)]
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(dataclasses.asdict(t) for t in closed)
        print(f"  trades saved → backtest_trades.csv")

    return {**m, "llm_calls": llm_calls, "trades_detail": closed}


# ─── DB status helper ─────────────────────────────────────────────────────────

def check_dbs() -> None:
    for name, path, table in [
        ("macro",     MACRO_DB,     "macro_history"),
        ("indicator", INDICATOR_DB, "ohlcv_30m"),
        ("news",      NEWS_DB,      "news"),
    ]:
        if not os.path.exists(path):
            print(f"  [{name}] MISSING  {path}"); continue
        conn = sqlite3.connect(path)
        try:
            n  = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            print(f"  [{name}] OK  {path}  rows={n:,}")
        except Exception as e:
            print(f"  [{name}] ERROR  {path}  {e}")
        conn.close()


if __name__ == "__main__":
    print("=== DB Status ===")
    check_dbs()
    print("\n=== Running Backtest ===")
    run()
