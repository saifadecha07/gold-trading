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
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

os.environ.setdefault("GOLD_AGENT_OFFLINE_MODE", "1")
import gold_agent as live_agent

from .prompts import assemble_full_prompt

# ─── Config ───────────────────────────────────────────────────────────────────

PROJECT_ROOT       = Path(__file__).resolve().parent.parent
INDICATOR_MACRO_DB = str(PROJECT_ROOT / "indicator_macro.db")
NEWS_DB            = str(PROJECT_ROOT / "new_history.db")

# LLM backend: "ollama" หรือ "gemini"
LLM_BACKEND    = os.getenv("LLM_BACKEND", "ollama").lower()

# Ollama
OLLAMA_URL         = os.getenv("OLLAMA_URL",         "http://localhost:11434/api/generate")
OLLAMA_MODEL       = os.getenv("OLLAMA_MODEL",       "qwen2.5:14b")
OLLAMA_TEMPERATURE = float(os.getenv("OLLAMA_TEMPERATURE", "0.0"))
OLLAMA_NUM_CTX     = int(os.getenv("OLLAMA_NUM_CTX", "4096"))
# ถ้าใช้ thinking model (deepseek-r1, qwq ฯลฯ) ตั้ง OLLAMA_THINK=true
OLLAMA_THINK       = os.getenv("OLLAMA_THINK", "false").lower() == "true"

# Gemini (ใช้เมื่อ LLM_BACKEND=gemini)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL   = os.getenv("GEMINI_BACKTEST_MODEL",   "gemini-2.5-flash")
THINKING_LEVEL = os.getenv("GEMINI_BACKTEST_THINKING", "low")

SL_ATR_MULT  = 1.0
TP_ATR_MULT  = 1.5
ATR_PERIOD   = 14
SPREAD_PERIOD = 14

POSITION_SIZE = float(os.getenv("BACKTEST_POSITION_SIZE", "1.0"))
COMMISSION_PER_SIDE = float(os.getenv("BACKTEST_COMMISSION_PER_SIDE", "0.0"))
BASE_SLIPPAGE_SPREAD_MULT = float(os.getenv("BACKTEST_BASE_SLIPPAGE_SPREAD_MULT", "0.02"))
WIDE_SLIPPAGE_SPREAD_MULT = float(os.getenv("BACKTEST_WIDE_SLIPPAGE_SPREAD_MULT", "0.05"))
MAX_LLM_RETRIES = int(os.getenv("BACKTEST_LLM_RETRIES", "2"))
INITIAL_CASH = float(os.getenv("BACKTEST_INITIAL_CASH", "1500"))
MIN_TRADE_AMOUNT = float(os.getenv("BACKTEST_MIN_TRADE_AMOUNT", str(live_agent.MIN_TRADE_AMOUNT_THB)))
CASH_BUFFER = float(os.getenv("BACKTEST_CASH_BUFFER", str(live_agent.CASH_BUFFER_THB)))
MAX_RECENT_TRANSACTIONS = int(os.getenv("BACKTEST_RECENT_TRANSACTIONS", "5"))
VERBOSE_LOG = os.getenv("BACKTEST_VERBOSE_LOG", "true").lower() == "true"

TRAIN_START = "2025-01-01"
TRAIN_END   = "2025-12-31"
TEST_START  = "2026-01-01"
TEST_END    = None  # None = ใช้ candle ล่าสุดใน DB อัตโนมัติ

N_TRAIN_EXAMPLES  = 8
LOOKAHEAD_CANDLES = 20   # สำหรับ label correct_action ใน train examples


# ─── DB Loading ───────────────────────────────────────────────────────────────

def _load_indicators() -> list[dict]:
    """โหลด ohlcv_30m จาก indicator_macro.db"""
    conn = sqlite3.connect(INDICATOR_MACRO_DB)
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
    """โหลด macro จาก indicator_macro.db (ตารางเดียวกัน)"""
    conn = sqlite3.connect(INDICATOR_MACRO_DB)
    rows = conn.execute(
        "SELECT datetime, dxy, roc_dxy, vix, us10y, usd_thb, roc_usd_thb "
        "FROM ohlcv_30m ORDER BY datetime ASC"
    ).fetchall()
    conn.close()
    timestamps = [r[0] for r in rows]
    data = [
        {
            "timestamp":    r[0],
            "DXY":          r[1],
            "ROC_DXY":      r[2],
            "VIX":          r[3],
            "US_10Y_Yield": r[4],
            "USD_THB":      r[5],
            "ROC_USD_THB":  r[6],
        }
        for r in rows
    ]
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
    idx = bisect.bisect_left(news_dates, date_only) - 1
    if idx < 0:
        return 0
    start = max(0, idx - 9)
    total = sum(round(s) for s in news_scores[start:idx + 1])
    return max(-2, min(2, total))


def _to_live_row(candle: dict) -> dict:
    row = dict(candle)
    row["MA_Signal"] = 1 if float(row.get("EMA_14") or 0) > float(row.get("EMA_30") or 0) else -1
    row.setdefault("Fibo_50", 0.0)
    row.setdefault("Fibo_61_8", 0.0)
    return row


def _to_live_news(news_score: int) -> dict:
    return {
        "Yahoo_Gold": [],
        "Finnhub_Macro": [],
        "sentiment_score": int(max(-2, min(2, news_score))),
    }




def _short_reason(text: str, limit: int = 140) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _fmt_num(value: float) -> str:
    return f"{float(value):,.2f}"


_LOG_HANDLE = None


def _flog(msg: str) -> None:
    if _LOG_HANDLE is not None:
        _LOG_HANDLE.write(msg + "\n")
        _LOG_HANDLE.flush()


def _debug_log(msg: str) -> None:
    if VERBOSE_LOG:
        _flog(msg)


# ─── ATR calculation ──────────────────────────────────────────────────────────

def _add_atr(candles: list[dict]) -> None:
    """คำนวณ ATR14 แบบ Wilder's smoothing แล้วใส่ใน candle dict in-place"""
    trs: list[float] = []
    prev_atr: Optional[float] = None
    for i, c in enumerate(candles):
        if i == 0:
            tr = c["High"] - c["Low"]
        else:
            hi, lo, pc = c["High"], c["Low"], candles[i - 1]["Close"]
            tr = max(hi - lo, abs(hi - pc), abs(lo - pc))
        trs.append(tr)

        if i < ATR_PERIOD - 1:
            c["ATR_14"] = round(tr, 4)
        elif i == ATR_PERIOD - 1:
            prev_atr = sum(trs) / ATR_PERIOD
            c["ATR_14"] = round(prev_atr, 4)
        else:
            prev_atr = (prev_atr * (ATR_PERIOD - 1) + tr) / ATR_PERIOD
            c["ATR_14"] = round(prev_atr, 4)


def _add_spread_stats(candles: list[dict]) -> None:
    ranges: list[float] = []
    for c in candles:
        spread = round(c["High"] - c["Low"], 4)
        ranges.append(spread)
        start = max(0, len(ranges) - SPREAD_PERIOD)
        avg_spread = sum(ranges[start:]) / len(ranges[start:])
        c["Spread"] = spread
        c["Avg_Spread"] = round(avg_spread, 4)


# ─── Regime detection ─────────────────────────────────────────────────────────

def _detect_regime(candle: dict) -> str:
    return live_agent._detect_market_regime(_to_live_row(candle))


def _score(candle: dict, macro: dict, news_score: int = 0) -> int:
    return live_agent._derive_signal_score(_to_live_row(candle), macro, news_score)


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


# ─── Walk-forward helpers ──────────────────────────────────────────────────────

def _compute_outcome(candle_idx: int, action: str, test_candles: list[dict], atr: float) -> str:
    """คำนวณ WIN/LOSS/NEUTRAL สำหรับ decision ที่ candle_idx โดยใช้ candle ถัดไปใน test_candles"""
    close = test_candles[candle_idx]["Close"]
    for future in test_candles[candle_idx + 1: candle_idx + 1 + LOOKAHEAD_CANDLES]:
        if action == "BUY":
            if future["High"] >= close + atr * TP_ATR_MULT:
                return "WIN"
            if future["Low"] <= close - atr * SL_ATR_MULT:
                return "LOSS"
        else:
            if future["Low"] <= close - atr * TP_ATR_MULT:
                return "WIN"
            if future["High"] >= close + atr * SL_ATR_MULT:
                return "LOSS"
    return "NEUTRAL"


def _examples_from_decisions(decisions: list[dict], test_candles: list[dict]) -> list[dict]:
    """แปลง decisions ที่ทำในเดือนนั้น → train examples สำหรับเดือนถัดไป"""
    examples = []
    for dec in decisions:
        c   = dec["candle"]
        idx = dec["global_idx"]
        act = dec["action"]
        atr = c.get("ATR_14") or c["Close"] * 0.001
        outcome = _compute_outcome(idx, act, test_candles, atr)
        s   = dec["score"]
        tag = "TP hit" if outcome == "WIN" else ("SL hit" if outcome == "LOSS" else "no clear exit")
        examples.append({
            "t_index":        idx,
            "close":          c["Close"],
            "ema14":          c["EMA_14"],
            "ema30":          c["EMA_30"],
            "macd_hist":      c["MACD_Histogram"],
            "rsi":            c["RSI"],
            "bb_upper":       c.get("BB_Upper") or 0.0,
            "bb_lower":       c.get("BB_Lower") or 0.0,
            "atr":            round(atr, 4),
            "regime":         _detect_regime(c),
            "dxy_roc":        dec["macro"].get("ROC_DXY") or 0.0,
            "usdthb_roc":     dec["macro"].get("ROC_USD_THB") or 0.0,
            "vix":            dec["macro"].get("VIX") or 0.0,
            "news_score":     dec["news_score"],
            "score":          s,
            "correct_action": act,
            "outcome":        outcome,
            "reasoning":      f"score={s:+d} regime={dec['regime']} {tag} [live:{dec['month']}]",
        })
    return examples


# ─── LLM call ─────────────────────────────────────────────────────────────────

def _parse_json(raw: str) -> dict:
    raw = raw.strip()
    # strip thinking tokens (deepseek-r1, qwq style)
    raw = re.sub(r'<think>[\s\S]*?</think>', '', raw).strip()
    match = re.search(r'```(?:json)?\s*([\s\S]*?)```', raw)
    if match:
        raw = match.group(1).strip()
    # ถ้ามีข้อความก่อน JSON ให้ตัดเฉพาะส่วน {...}
    brace = raw.find('{')
    if brace > 0:
        raw = raw[brace:]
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
    body: dict = {
        "model":   OLLAMA_MODEL,
        "prompt":  full_prompt,
        "stream":  False,
        "options": {
            "num_ctx":     OLLAMA_NUM_CTX,
            "temperature": OLLAMA_TEMPERATURE,
        },
    }
    if OLLAMA_THINK:
        body["think"] = True          # deepseek-r1 / qwq — reasoning tokens แยกใน field "thinking"
    else:
        body["format"] = "json"       # non-thinking model — บังคับ JSON ตรงๆ
    resp = requests.post(OLLAMA_URL, json=body, timeout=180)
    resp.raise_for_status()
    data = resp.json()
    raw  = data.get("response", "")
    if not raw.strip():
        raise ValueError("Ollama returned empty response (prompt may exceed context window)")
    if OLLAMA_THINK and data.get("thinking"):
        _flog(f"    [think] {str(data['thinking'])[:120]}...")
    return _parse_json(raw)


def _rule_action(score: int, regime: str) -> str:
    return live_agent._score_to_action(score)


def _fallback_confidence(score: int, regime: str) -> float:
    edge = max(0, abs(score) - 2)
    return round(min(0.95, 0.55 + edge * 0.08), 2)


def _apply_live_trade_overrides(
    decision: dict,
    candle: dict,
) -> dict:
    action = str(decision.get("action", "HOLD")).upper()
    current_price = float(candle["Close"])
    atr = float(candle.get("ATR_14") or 0.0)
    before_amount = float(decision.get("trade_amount_thb", decision.get("trade_amount_usd", 0.0)) or 0.0)
    before_sl = float(decision.get("stop_loss_price", 0.0) or 0.0)
    before_tp = float(decision.get("take_profit_price", 0.0) or 0.0)

    if action == "HOLD":
        decision["trade_amount_usd"] = 0.0
        decision["trade_amount_thb"] = 0.0
        decision["stop_loss_price"] = 0.0
        decision["take_profit_price"] = 0.0
        _debug_log(
            f"    [OVERRIDE] HOLD -> amount {_fmt_num(before_amount)} -> 0.00 | "
            f"SL {_fmt_num(before_sl)} -> 0.00 | TP {_fmt_num(before_tp)} -> 0.00"
        )
        return decision

    # SL/TP ไม่ override ที่นี่ — _open_trade() คำนวณจาก ATR * sl_mult/tp_mult เองตอนเปิด trade
    _debug_log(
        f"    [OVERRIDE] {action} @ {_fmt_num(current_price)} ATR={_fmt_num(atr)} | "
        f"SL/TP will be set by _open_trade (LLM suggested sl={_fmt_num(before_sl)} tp={_fmt_num(before_tp)})"
    )
    return decision


def _get_decision(
    full_prompt: str,
    derived_score: int,
    regime: str,
    candle: Optional[dict] = None,
    macro: Optional[dict] = None,
    news_score: int = 0,
) -> dict:
    errors: list[str] = []

    for attempt in range(1, MAX_LLM_RETRIES + 2):
        try:
            llm_result = _call_llm(full_prompt)
            action = str(llm_result.get("action", "HOLD")).upper().strip()
            if action not in {"BUY", "SELL", "HOLD"}:
                raise ValueError(f"invalid action: {action!r}")

            confidence = float(llm_result.get("confidence_score", 0.5))
            confidence = max(0.1, min(1.0, confidence))
            trade_amount = float(
                llm_result.get("trade_amount_thb", llm_result.get("trade_amount_usd", 0.0)) or 0.0
            )
            stop_loss_price = float(llm_result.get("stop_loss_price", 0.0) or 0.0)
            take_profit_price = float(llm_result.get("take_profit_price", 0.0) or 0.0)
            reasoning = str(llm_result.get("reasoning", "")).strip()
            if not reasoning:
                reasoning = f"LLM returned {action} with derived score {derived_score:+d}"

            _debug_log(
                f"    [LLM RAW] action={action} amount={_fmt_num(trade_amount)} "
                f"sl={_fmt_num(stop_loss_price)} tp={_fmt_num(take_profit_price)} "
                f"conf={confidence:.2f} reason={_short_reason(reasoning)}"
            )

            result = {
                "action": action,
                "trade_amount_usd": max(0.0, trade_amount),
                "trade_amount_thb": max(0.0, trade_amount),
                "stop_loss_price": max(0.0, stop_loss_price),
                "take_profit_price": max(0.0, take_profit_price),
                "confidence": confidence,
                "confidence_score": confidence,
                "reasoning": reasoning,
                "source": "llm",
                "attempts": attempt,
            }

            final_result = _apply_live_trade_overrides(result, candle)
            _debug_log(
                f"    [FINAL] action={final_result['action']} amount={_fmt_num(final_result.get('trade_amount_thb', 0.0))} "
                f"sl={_fmt_num(final_result.get('stop_loss_price', 0.0))} tp={_fmt_num(final_result.get('take_profit_price', 0.0))} "
                f"src={final_result['source']}"
            )
            return final_result
        except Exception as e:
            errors.append(str(e))
            _flog(f"  LLM attempt {attempt}/{MAX_LLM_RETRIES + 1} failed: {e}")

    fallback = {
        "action": _rule_action(derived_score, regime),
        "trade_amount_usd": 0.0,
        "trade_amount_thb": 0.0,
        "stop_loss_price": 0.0,
        "take_profit_price": 0.0,
        "confidence": _fallback_confidence(derived_score, regime),
        "confidence_score": _fallback_confidence(derived_score, regime),
        "reasoning": (
            f"Fallback to gold_agent rule after LLM failure(s): "
            f"{'; '.join(errors[-2:]) or 'unknown error'}"
        ),
        "source": "fallback",
        "attempts": MAX_LLM_RETRIES + 1,
    }
    final_fallback = _apply_live_trade_overrides(fallback, candle)
    _debug_log(
        f"    [FALLBACK] action={final_fallback['action']} amount={_fmt_num(final_fallback.get('trade_amount_thb', 0.0))} "
        f"sl={_fmt_num(final_fallback.get('stop_loss_price', 0.0))} tp={_fmt_num(final_fallback.get('take_profit_price', 0.0))} "
        f"conf={float(final_fallback.get('confidence_score', 0.0)):.2f}"
    )
    return final_fallback


# ─── Trade data structures ────────────────────────────────────────────────────

@dataclass
class OpenTrade:
    entry_ts:    str
    direction:   str
    signal_price: float
    entry_price: float
    sl:          float
    tp:          float
    score:       int
    confidence:  float = 0.0
    entry_slippage: float = 0.0
    fees_paid:   float = 0.0
    decision_source: str = "llm"
    llm_reasoning: str = ""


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
    signal_price:  float = 0.0
    entry_slippage: float = 0.0
    exit_slippage: float = 0.0
    fees_paid:     float = 0.0
    decision_source: str = "llm"
    llm_reasoning: str = ""


# ─── Trade helpers ────────────────────────────────────────────────────────────

def _calc_slippage(candle: dict) -> float:
    spread = float(candle.get("Spread") or (candle["High"] - candle["Low"]))
    avg_spread = float(candle.get("Avg_Spread") or spread)
    mult = WIDE_SLIPPAGE_SPREAD_MULT if avg_spread > 0 and spread > avg_spread * 1.5 else BASE_SLIPPAGE_SPREAD_MULT
    return round(max(0.0, spread * mult), 4)


def _apply_exit_fill(target_price: float, direction: str, candle: dict) -> tuple[float, float]:
    slippage = _calc_slippage(candle)
    if direction == "BUY":
        return round(target_price - slippage, 4), slippage
    return round(target_price + slippage, 4), slippage


def _open_trade(
    candle:     dict,
    direction:  str,
    score:      int,
    confidence: float,
    reasoning:  str,
    source:     str,
    sl_mult:    float,
    tp_mult:    float,
) -> OpenTrade:
    signal_price = candle["Close"]
    atr   = candle.get("ATR_14") or signal_price * 0.001
    entry_slippage = _calc_slippage(candle)
    price = round(signal_price + entry_slippage, 4) if direction == "BUY" else round(signal_price - entry_slippage, 4)
    if direction == "BUY":
        sl, tp = price - atr * sl_mult, price + atr * tp_mult
    else:
        sl, tp = price + atr * sl_mult, price - atr * tp_mult
    return OpenTrade(
        entry_ts=candle["timestamp"], direction=direction,
        signal_price=signal_price, entry_price=price, sl=round(sl, 4), tp=round(tp, 4),
        score=score, confidence=confidence, entry_slippage=entry_slippage,
        fees_paid=round(COMMISSION_PER_SIDE * POSITION_SIZE, 4),
        decision_source=source, llm_reasoning=reasoning,
    )


def _check_exit(trade: OpenTrade, candle: dict) -> Optional[ClosedTrade]:
    hi, lo, op, ts = candle["High"], candle["Low"], candle["Open"], candle["timestamp"]
    if trade.direction == "BUY":
        if op <= trade.sl:
            # gap down ทะลุ SL ตั้งแต่เปิด — fill ที่ Open จริง (แย่กว่า SL)
            raw_exit_px, result = op, "LOSS"
        elif lo <= trade.sl:
            raw_exit_px, result = trade.sl, "LOSS"
        elif op >= trade.tp:
            # gap up ทะลุ TP ตั้งแต่เปิด — fill ที่ Open จริง (ดีกว่า TP)
            raw_exit_px, result = op, "WIN"
        elif hi >= trade.tp:
            raw_exit_px, result = trade.tp, "WIN"
        else:
            return None
    else:
        if op >= trade.sl:
            # gap up ทะลุ SL ตั้งแต่เปิด — fill ที่ Open จริง
            raw_exit_px, result = op, "LOSS"
        elif hi >= trade.sl:
            raw_exit_px, result = trade.sl, "LOSS"
        elif op <= trade.tp:
            # gap down ทะลุ TP ตั้งแต่เปิด — fill ที่ Open จริง
            raw_exit_px, result = op, "WIN"
        elif lo <= trade.tp:
            raw_exit_px, result = trade.tp, "WIN"
        else:
            return None
    exit_px, exit_slippage = _apply_exit_fill(raw_exit_px, trade.direction, candle)
    gross_pnl = (
        exit_px - trade.entry_price
        if trade.direction == "BUY"
        else trade.entry_price - exit_px
    ) * POSITION_SIZE
    fees_paid = round(trade.fees_paid + COMMISSION_PER_SIDE * POSITION_SIZE, 4)
    pnl = gross_pnl - fees_paid
    return ClosedTrade(
        entry_ts=trade.entry_ts, exit_ts=ts, direction=trade.direction,
        entry_price=trade.entry_price, exit_price=exit_px,
        sl=trade.sl, tp=trade.tp, score=trade.score, confidence=trade.confidence,
        result=result, pnl_usd=round(pnl, 4), signal_price=trade.signal_price,
        entry_slippage=trade.entry_slippage, exit_slippage=exit_slippage,
        fees_paid=fees_paid, decision_source=trade.decision_source,
        llm_reasoning=trade.llm_reasoning,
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




# ─── Quality example selector ─────────────────────────────────────────────────

def _select_examples(pool: list[dict], n: int = N_TRAIN_EXAMPLES) -> list[dict]:
    """
    เลือก examples ที่ดีที่สุดจาก pool
    Priority: |score| สูงสุด (signal ชัดที่สุด)
    Guarantee: อย่างน้อย 2 LOSS (ถ้ามี) เพื่อให้ LLM รู้ pattern ที่ไม่ควรทำ
    """
    if len(pool) <= n:
        return list(pool)

    wins    = sorted([e for e in pool if e["outcome"] == "WIN"],
                     key=lambda e: abs(e["score"]), reverse=True)
    losses  = sorted([e for e in pool if e["outcome"] == "LOSS"],
                     key=lambda e: abs(e["score"]), reverse=True)
    neutrals = sorted([e for e in pool if e["outcome"] == "NEUTRAL"],
                      key=lambda e: abs(e["score"]), reverse=True)

    # Guarantee ≥2 LOSS ถ้ามี → เหลือ slot ให้ WIN เติม
    guaranteed_loss = losses[:2]
    remaining_slots = n - len(guaranteed_loss)

    # เติม WIN ก่อน (ดีที่สุดตาม |score|) แล้วค่อย NEUTRAL
    fill_pool = wins + neutrals + losses[2:]
    fill_pool_ranked = sorted(fill_pool, key=lambda e: abs(e["score"]), reverse=True)

    seen: set[int] = {id(e) for e in guaranteed_loss}
    fill: list[dict] = []
    for e in fill_pool_ranked:
        if len(fill) >= remaining_slots:
            break
        if id(e) not in seen:
            fill.append(e)
            seen.add(id(e))

    selected = guaranteed_loss + fill
    selected.sort(key=lambda e: e["t_index"])
    return selected[:n]


# ─── Walk-forward engine ──────────────────────────────────────────────────────

def _run_walk_forward(
    period_label:     str,
    candles_period:   list[dict],
    initial_examples: list[dict],
    mac_ts:           list[str],
    mac_data:         list[dict],
    news_dates:       list[str],
    news_scores:      list[float],
    sl_mult:          float,
    tp_mult:          float,
    blind_mode:       bool = True,
) -> tuple[list[ClosedTrade], list[dict], int, int, dict[str, int]]:
    """
    Walk-forward loop สำหรับ 1 period (train หรือ test)
    Returns: (closed_trades, live_examples, llm_calls, llm_fallbacks)
    """
    month_groups: dict[str, list[int]] = {}
    for i, c in enumerate(candles_period):
        mk = c["timestamp"][:7]
        month_groups.setdefault(mk, []).append(i)

    open_trade: Optional[OpenTrade] = None
    closed:     list[ClosedTrade]   = []
    llm_calls     = 0
    llm_fallbacks = 0
    live_examples: list[dict] = []
    decision_counts = {"BUY": 0, "SELL": 0, "HOLD": 0}
    total_days_done = 0
    cum_tp = 0
    cum_sl = 0
    total_stats = {
        "candles": 0, "no_macro": 0, "errors": 0,
        "no_entry": 0, "hold_pos": 0, "exit_early": 0,
        "tp_hit": 0, "sl_hit": 0, "timeout": 0,
    }

    for month_key in sorted(month_groups.keys()):
        combined = _select_examples(initial_examples + live_examples)
        ex_w = sum(1 for e in combined if e["outcome"] == "WIN")
        ex_l = sum(1 for e in combined if e["outcome"] == "LOSS")
        unique_days_in_month = len(set(
            candles_period[i]["timestamp"][:10] for i in month_groups[month_key]
        ))
        print(f"\n[{period_label}] {month_key}  {unique_days_in_month} วัน | "
              f"examples={len(combined)} W={ex_w} L={ex_l} | "
              f"ผ่านมาแล้ว {total_days_done} วัน")

        month_decisions: list[dict] = []
        m = {"candles": 0, "no_macro": 0, "errors": 0,
             "BUY": 0, "SELL": 0, "HOLD": 0,
             "no_entry": 0, "hold_pos": 0, "exit_early": 0,
             "tp_hit": 0, "sl_hit": 0}
        score_dist: dict[int, int] = {}

        for i in month_groups[month_key]:
            candle = candles_period[i]
            ts     = candle["timestamp"]
            m["candles"] += 1
            total_stats["candles"] += 1

            # ── 1. ตรวจ TP/SL exit ──────────────────────────────────────────
            exit_tag = ""
            if open_trade:
                tp_sl = _check_exit(open_trade, candle)
                if tp_sl:
                    closed.append(tp_sl)
                    hit = "TP" if tp_sl.result == "WIN" else "SL"
                    exit_tag = f"{hit} HIT → {tp_sl.result} pnl={tp_sl.pnl_usd:+.4f}"
                    m[f"{'tp' if hit=='TP' else 'sl'}_hit"] += 1
                    total_stats[f"{'tp' if hit=='TP' else 'sl'}_hit"] += 1
                    _flog(f"  *** [{ts}] {exit_tag} (was {open_trade.direction}@{open_trade.entry_price:.2f})")
                    open_trade = None

            macro      = _lookup_macro(ts, mac_ts, mac_data)
            news_score = _lookup_news(ts, news_dates, news_scores)
            pos_tag    = (f"IN_{open_trade.direction}@{open_trade.entry_price:.2f}"
                          if open_trade else "FLAT")

            if not macro:
                m["no_macro"] += 1
                total_stats["no_macro"] += 1
                _flog(f"  [{ts}] NO_MACRO | {pos_tag}" + (f" | {exit_tag}" if exit_tag else ""))
                continue

            try:
                derived = _score(candle, macro, news_score)
                regime  = _detect_regime(candle)
                atr     = candle.get("ATR_14") or candle["Close"] * 0.001
                score_dist[derived] = score_dist.get(derived, 0) + 1

                # ── Fast path: skip LLM เมื่อ score = 0 เป๊ะ (ไม่มีทาง BUY/SELL) ──
                if not open_trade and derived == 0:
                    taken = "NO_ENTRY"
                    m["no_entry"] += 1
                    total_stats["no_entry"] += 1
                    decision_counts["HOLD"] = decision_counts.get("HOLD", 0) + 1
                    m["HOLD"] = m.get("HOLD", 0) + 1
                    _flog(f"  [{ts}] s=0 {regime[:4]} | {pos_tag} | skip | NO_ENTRY")
                    continue

                full_prompt = assemble_full_prompt(combined, {
                    "t_index":       i,
                    "close":         candle["Close"],
                    "ema14":         candle["EMA_14"],
                    "ema30":         candle["EMA_30"],
                    "macd_hist":     candle["MACD_Histogram"],
                    "rsi":           candle["RSI"],
                    "bb_upper":      candle.get("BB_Upper") or 0.0,
                    "bb_lower":      candle.get("BB_Lower") or 0.0,
                    "atr":           float(atr),
                    "regime":        regime,
                    "dxy_roc":       macro.get("ROC_DXY") or 0.0,
                    "usdthb_roc":    macro.get("ROC_USD_THB") or 0.0,
                    "vix":           macro.get("VIX") or 0.0,
                    "news_score":    news_score,
                    "derived_score": derived,
                    "blind_mode":    True,
                })

                llm_result = _get_decision(
                    full_prompt, derived, regime, candle=candle, macro=macro, news_score=news_score
                )
                llm_calls += 1
                action     = llm_result["action"]
                decision_counts[action] = decision_counts.get(action, 0) + 1
                m[action] = m.get(action, 0) + 1
                confidence = float(llm_result["confidence"])
                reasoning  = llm_result["reasoning"]
                source     = llm_result["source"]
                if source != "llm":
                    llm_fallbacks += 1

                # ── 2. ตัดสินใจว่าจะทำอะไรกับแท่งนี้ ──────────────────────
                taken = ""
                if open_trade:
                    opposite = (
                        (open_trade.direction == "BUY"  and action == "SELL") or
                        (open_trade.direction == "SELL" and action == "BUY")
                    )
                    if opposite:
                        exit_px, exit_slip = _apply_exit_fill(
                            candle["Close"], open_trade.direction, candle
                        )
                        gross = (
                            exit_px - open_trade.entry_price
                            if open_trade.direction == "BUY"
                            else open_trade.entry_price - exit_px
                        ) * POSITION_SIZE
                        fees = round(open_trade.fees_paid + COMMISSION_PER_SIDE * POSITION_SIZE, 4)
                        pnl  = gross - fees
                        closed.append(ClosedTrade(
                            entry_ts=open_trade.entry_ts, exit_ts=ts,
                            direction=open_trade.direction,
                            entry_price=open_trade.entry_price, exit_price=exit_px,
                            sl=open_trade.sl, tp=open_trade.tp,
                            score=open_trade.score, confidence=open_trade.confidence,
                            result="EXIT_EARLY", pnl_usd=round(pnl, 4),
                            signal_price=open_trade.signal_price,
                            entry_slippage=open_trade.entry_slippage,
                            exit_slippage=exit_slip, fees_paid=fees,
                            decision_source=source, llm_reasoning=reasoning,
                        ))
                        taken = f"EXIT_EARLY pnl={pnl:+.4f}"
                        m["exit_early"] += 1
                        total_stats["exit_early"] += 1
                        open_trade = None
                    else:
                        taken = "HOLD_POS"
                        m["hold_pos"] += 1
                        total_stats["hold_pos"] += 1
                else:
                    if action in ("BUY", "SELL"):
                        open_trade = _open_trade(
                            candle, action, derived, confidence,
                            reasoning, source, sl_mult, tp_mult,
                        )
                        month_decisions.append({
                            "global_idx": i,
                            "candle":     candle,
                            "action":     action,
                            "macro":      macro,
                            "news_score": news_score,
                            "score":      derived,
                            "regime":     regime,
                            "month":      month_key,
                        })
                        taken = (f"OPEN {action} entry={open_trade.entry_price:.2f} "
                                 f"SL={open_trade.sl:.2f} TP={open_trade.tp:.2f}")
                    else:
                        taken = "NO_ENTRY"
                        m["no_entry"] += 1
                        total_stats["no_entry"] += 1

                # ── 3. Log ทุกแท่ง ──────────────────────────────────────────
                _flog(
                    f"  [{ts}] s={derived:+d} {regime[:4]} | {pos_tag}"
                    f" | llm={action}({confidence:.2f}) [{source[:3]}]"
                    f" | {taken}"
                )

            except Exception as e:
                m["errors"] += 1
                total_stats["errors"] += 1
                _flog(f"  [{ts}] ERROR: {e}")
                continue

        new_examples = _examples_from_decisions(month_decisions, candles_period)
        live_examples.extend(new_examples)
        lw = sum(1 for e in new_examples if e["outcome"] == "WIN")
        ll = sum(1 for e in new_examples if e["outcome"] == "LOSS")
        ln = sum(1 for e in new_examples if e["outcome"] == "NEUTRAL")

        total_days_done += unique_days_in_month
        cum_tp += m["tp_hit"]
        cum_sl += m["sl_hit"]

        # บันทึกรายละเอียดลง log file
        pos_scores = sum(v for k, v in score_dist.items() if k > 0)
        neg_scores = sum(v for k, v in score_dist.items() if k < 0)
        zero_scores = score_dist.get(0, 0)
        score_min = min(score_dist.keys()) if score_dist else 0
        score_max = max(score_dist.keys()) if score_dist else 0
        _flog(f"\n  [{month_key}] candles={m['candles']} no_macro={m['no_macro']} errors={m['errors']}")
        _flog(f"  signals  BUY={m['BUY']} SELL={m['SELL']} HOLD={m['HOLD']}")
        _flog(f"  actions  open={m['BUY']+m['SELL']-m['exit_early']} no_entry={m['no_entry']} "
              f"hold_pos={m['hold_pos']} exit_early={m['exit_early']}")
        _flog(f"  exits    TP={m['tp_hit']} SL={m['sl_hit']}")
        _flog(f"  scores   +={pos_scores} 0={zero_scores} -={neg_scores} range=[{score_min:+d},{score_max:+d}]")
        _flog(f"  labeled  {len(new_examples)} new examples  W={lw} L={ll} N={ln}")

        # แสดงสรุปรายเดือนใน terminal
        month_exits = m["tp_hit"] + m["sl_hit"]
        month_acc = round(m["tp_hit"] / month_exits * 100, 1) if month_exits > 0 else 0.0
        cum_exits = cum_tp + cum_sl
        cum_acc = round(cum_tp / cum_exits * 100, 1) if cum_exits > 0 else 0.0
        print(f"  → B={m['BUY']} S={m['SELL']} H={m['HOLD']} | "
              f"TP={m['tp_hit']} SL={m['sl_hit']} Acc={month_acc}% | "
              f"รวม TP={cum_tp} SL={cum_sl} Acc={cum_acc}% | "
              f"ผ่าน {total_days_done} วัน")

    # ปิด trade ค้างสิ้นสุด period
    if open_trade and candles_period:
        last = candles_period[-1]
        exit_px, exit_slippage = _apply_exit_fill(last["Close"], open_trade.direction, last)
        gross_pnl = (
            exit_px - open_trade.entry_price
            if open_trade.direction == "BUY"
            else open_trade.entry_price - exit_px
        ) * POSITION_SIZE
        fees_paid = round(open_trade.fees_paid + COMMISSION_PER_SIDE * POSITION_SIZE, 4)
        pnl = gross_pnl - fees_paid
        closed.append(ClosedTrade(
            entry_ts=open_trade.entry_ts, exit_ts=last["timestamp"],
            direction=open_trade.direction, entry_price=open_trade.entry_price,
            exit_price=exit_px, sl=open_trade.sl, tp=open_trade.tp,
            score=open_trade.score, confidence=open_trade.confidence,
            result="TIMEOUT", pnl_usd=round(pnl, 4), signal_price=open_trade.signal_price,
            entry_slippage=open_trade.entry_slippage, exit_slippage=exit_slippage,
            fees_paid=fees_paid, decision_source=open_trade.decision_source,
            llm_reasoning=open_trade.llm_reasoning,
        ))

    return closed, live_examples, llm_calls, llm_fallbacks, decision_counts


# ─── Main run ─────────────────────────────────────────────────────────────────

def run(
    sl_mult: float = SL_ATR_MULT,
    tp_mult: float = TP_ATR_MULT,
    blind_mode: bool = True,
    export_csv: bool = True,
    temperature: float = 0.0,
) -> dict:
    global OLLAMA_TEMPERATURE, _LOG_HANDLE
    OLLAMA_TEMPERATURE = temperature
    if LLM_BACKEND == "gemini" and not GEMINI_API_KEY:
        raise EnvironmentError("GEMINI_API_KEY not set")

    log_path = PROJECT_ROOT / f"backtest_log_temp{temperature:.1f}.txt"
    _LOG_HANDLE = open(log_path, "w", encoding="utf-8")
    print(f"Log รายละเอียด → {log_path}")
    print(f"LLM backend: {LLM_BACKEND} | model: {OLLAMA_MODEL if LLM_BACKEND == 'ollama' else GEMINI_MODEL}")

    print("Loading indicators...", flush=True)
    candles = _load_indicators()
    _add_atr(candles)
    _add_spread_stats(candles)
    print(f"  {len(candles):,} candles | ATR14 calculated")

    print("Loading macro & news index...", flush=True)
    mac_ts, mac_data = _load_macro_index()
    news_dates, news_scores = _load_news_index()
    print(f"  macro={len(mac_ts):,} rows | news={len(news_dates):,} rows")

    shared = dict(
        mac_ts=mac_ts,
        mac_data=mac_data,
        news_dates=news_dates,
        news_scores=news_scores,
        blind_mode=blind_mode,
    )

    # หา TEST_END อัตโนมัติจาก candle ล่าสุด
    test_end = TEST_END or (candles[-1]["timestamp"][:10] if candles else "2099-12-31")

    train_candles = [c for c in candles if TRAIN_START <= c["timestamp"] <= TRAIN_END]
    print(f"\n{'='*52}")
    print(f"PHASE 1 - TRAIN WALK-FORWARD 2025 ({len(train_candles):,} candles, signal-only)")
    print(f"{'='*52}")
    train_closed, train_examples, train_calls, train_fallbacks, train_decisions = _run_walk_forward(
        "TRAIN", train_candles, [], sl_mult=sl_mult, tp_mult=tp_mult, **shared
    )
    mt = _metrics(train_closed)
    print(
        f"\n  [TRAIN 2025] trades={mt.get('trades', 0)} | win_rate={mt.get('win_rate', 0)}% "
        f"| pnl={mt.get('total_pnl', 0)} | llm_calls={train_calls} | fallbacks={train_fallbacks} "
        f"| signals B/S/H={train_decisions['BUY']}/{train_decisions['SELL']}/{train_decisions['HOLD']}"
    )

    test_candles = [c for c in candles if TEST_START <= c["timestamp"] <= test_end]
    initial_for_test = _select_examples(train_examples)
    print(f"\n{'='*52}")
    print(f"PHASE 2 - TEST WALK-FORWARD 2026 ({len(test_candles):,} candles, signal-only)")
    print(f"  Range: {TEST_START} → {test_end}")
    print(f"  Starting with {len(initial_for_test)} examples from 2025 walk-forward")
    print(f"{'='*52}")
    test_closed, _, test_calls, test_fallbacks, test_decisions = _run_walk_forward(
        "TEST", test_candles, initial_for_test, sl_mult=sl_mult, tp_mult=tp_mult, **shared
    )

    m = _metrics(test_closed)
    active_model = OLLAMA_MODEL if LLM_BACKEND == "ollama" else GEMINI_MODEL
    total_decisions = {
        "BUY": train_decisions["BUY"] + test_decisions["BUY"],
        "SELL": train_decisions["SELL"] + test_decisions["SELL"],
        "HOLD": train_decisions["HOLD"] + test_decisions["HOLD"],
    }

    def _acc(wins: int, losses: int) -> str:
        total = wins + losses
        return f"{round(wins / total * 100, 1)}%" if total > 0 else "N/A"

    print(f"\n{'='*52}")
    print(f"BACKTEST RESULTS  [{LLM_BACKEND.upper()} / {active_model}]")
    print("  --- TRAIN 2025 ---")
    print(f"  LLM calls   : {train_calls:,}  |  Fallbacks: {train_fallbacks:,}")
    print(f"  Signals     : BUY={train_decisions['BUY']} SELL={train_decisions['SELL']} HOLD={train_decisions['HOLD']}")
    print(f"  Trades      : {mt.get('trades', 0)}  |  Accuracy: {_acc(mt.get('wins', 0), mt.get('losses', 0))}")
    print(f"  Wins/Losses : {mt.get('wins', 0)}/{mt.get('losses', 0)}")
    print(f"  Total P&L   : {mt.get('total_pnl', 0)} USD")
    print("  --- TEST 2026 ---")
    print(f"  LLM calls   : {test_calls:,}  |  Fallbacks: {test_fallbacks:,}")
    print(f"  Signals     : BUY={test_decisions['BUY']} SELL={test_decisions['SELL']} HOLD={test_decisions['HOLD']}")
    print(f"  Trades      : {m.get('trades', 0)}  |  Accuracy: {_acc(m.get('wins', 0), m.get('losses', 0))}")
    print(f"  Wins/Losses : {m.get('wins', 0)}/{m.get('losses', 0)}")
    print(f"  Total P&L   : {m.get('total_pnl', 0)} USD")
    print(f"  Avg P&L     : {m.get('avg_pnl', 0)} USD")
    print(f"  Sharpe      : {m.get('sharpe', 0)}")
    print(f"  Max drawdown: {m.get('max_drawdown', 0)} USD")
    print("  --- ROUND TOTAL SIGNALS ---")
    print(f"  BUY={total_decisions['BUY']} SELL={total_decisions['SELL']} HOLD={total_decisions['HOLD']}")
    print(f"{'='*52}")

    all_trades = train_closed + test_closed
    if export_csv and all_trades:
        fname = PROJECT_ROOT / f"backtest_trades_temp{temperature:.1f}.csv"
        with open(fname, "w", newline="", encoding="utf-8") as f:
            fields = [fld.name for fld in dataclasses.fields(ClosedTrade)]
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(dataclasses.asdict(t) for t in all_trades)
        print(f"  trades saved -> {fname} ({len(train_closed)} train + {len(test_closed)} test)")

    if _LOG_HANDLE:
        _LOG_HANDLE.close()
        _LOG_HANDLE = None

    return {
        **m,
        "buy_signals": total_decisions["BUY"],
        "sell_signals": total_decisions["SELL"],
        "hold_signals": total_decisions["HOLD"],
        "llm_calls": train_calls + test_calls,
        "llm_fallbacks": train_fallbacks + test_fallbacks,
        "trades_detail": all_trades,
    }


# ─── DB status helper ─────────────────────────────────────────────────────────

def check_dbs() -> None:
    for name, path, table in [
        ("indicator_macro", INDICATOR_MACRO_DB, "ohlcv_30m"),
        ("news",            NEWS_DB,            "news"),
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


def main() -> None:
    print("=== DB Status ===")
    check_dbs()

    TEMPERATURES = [0.0, 0.4]
    summary: list[dict] = []

    for temp in TEMPERATURES:
        print(f"\n{'#'*52}")
        print(f"# ROUND temp={temp:.1f}")
        print(f"{'#'*52}")
        result = run(temperature=temp)
        summary.append({
            "temperature":  temp,
            "trades":       result.get("trades", 0),
            "buy_signals":  result.get("buy_signals", 0),
            "sell_signals": result.get("sell_signals", 0),
            "hold_signals": result.get("hold_signals", 0),
            "wins":         result.get("wins", 0),
            "losses":       result.get("losses", 0),
            "win_rate":     result.get("win_rate", 0),
            "total_pnl":    result.get("total_pnl", 0),
            "avg_pnl":      result.get("avg_pnl", 0),
            "sharpe":       result.get("sharpe", 0),
            "max_drawdown": result.get("max_drawdown", 0),
            "llm_calls":    result.get("llm_calls", 0),
            "llm_fallbacks":result.get("llm_fallbacks", 0),
        })

    print(f"\n{'='*52}")
    print(f"SUMMARY — {len(summary)} ROUNDS")
    print(f"{'='*52}")
    print(
        f"{'temp':>6} {'trades':>7} {'B':>5} {'S':>5} {'H':>5} "
        f"{'wins':>6} {'loss':>6} {'win%':>6} {'pnl':>10} {'sharpe':>8}"
    )
    for s in summary:
        print(
            f"{s['temperature']:>6.1f} {s['trades']:>7} {s['buy_signals']:>5} {s['sell_signals']:>5} "
            f"{s['hold_signals']:>5} {s['wins']:>6} {s['losses']:>6} {s['win_rate']:>6.1f} "
            f"{s['total_pnl']:>10.4f} {s['sharpe']:>8.3f}"
        )

    with open(PROJECT_ROOT / "backtest_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=summary[0].keys())
        w.writeheader()
        w.writerows(summary)
    print("\n  summary saved → backtest_summary.csv")
