"""
Flask API backend — wraps gold_agent.py and serves data to the HTML frontend.
Run:  python app.py
Deps: pip install flask flask-cors APScheduler
"""
from flask import Flask, jsonify, request
from flask_cors import CORS
import traceback
import threading
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
_TZ_THAI = ZoneInfo("Asia/Bangkok")
from apscheduler.schedulers.background import BackgroundScheduler
from zoneinfo import ZoneInfo

# load .env when running locally (ignored if vars already set)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import pandas as pd
import yfinance as yf
import gold_agent as agent

app = Flask(__name__, static_folder=".", static_url_path="")
CORS(app)

# ─── Scheduler ───────────────────────────────────────────────────────────────
# fast_check_job : ทุก 5 นาที  — pre-filter ด้วย cached indicators + live price
# alpha_job      : ทุก 45 นาที — full_check(alpha_mode) เฉพาะเมื่อ quota ครบแล้ว
# tp_sl_monitor  : ทุก 5 นาที  — ตรวจ TP/SL hit (1 Hua Seng Heng call เท่านั้น)

_next_run_at: datetime = None
_agent_status = {"state": "idle", "error": None}  # idle | running | success | error
_scheduler_lock  = threading.Lock()   # ป้องกัน race บน _next_run_at / _agent_status
_portfolio_lock  = threading.Lock()   # serialize concurrent BUY/SELL transaction writes


def _fast_check_run():
    """Pre-filter ทุก 5 นาที — เรียก Twelve Data + LLM เฉพาะเมื่อ fast_score สูงพอ"""
    global _next_run_at, _agent_status
    with _scheduler_lock:
        _agent_status = {"state": "running", "error": None}
    try:
        # ตรวจ fetched_at ก่อน/หลัง เพื่อรู้ว่า run_agent() ถูก trigger จริงหรือแค่ HOLD
        # ต้อง acquire lock ป้องกัน race กับ HTTP thread ที่อ่าน _last_run_data พร้อมกัน
        with agent._last_run_data_lock:
            _before = agent._last_run_data.get("fetched_at")
        agent.fast_check()
        with agent._last_run_data_lock:
            _after = agent._last_run_data.get("fetched_at")
        with _scheduler_lock:
            _agent_status = {"state": "success", "error": None}
            if _after != _before:  # run_agent() ถูก trigger → flush market cache
                _market_cache.clear()
    except Exception as e:
        with _scheduler_lock:
            _agent_status = {"state": "error", "error": str(e)}
        print(f"[FAST CHECK ERROR] {e}", flush=True)
    finally:
        job = scheduler.get_job("fast_check_job")
        next_t = job.next_run_time if (job and job.next_run_time) else datetime.now(timezone.utc) + timedelta(minutes=5)
        with _scheduler_lock:
            _next_run_at = next_t


def _alpha_run():
    """Alpha check ทุก 45 นาที — รันเฉพาะเมื่อ quota session ครบแล้ว"""
    session = agent.get_current_session()
    if not session:
        return
    trade_count = agent.get_session_trade_count(session["quota_start"], session["quota_end"])
    if trade_count < agent.QUOTA_MIN_TRADES:
        print(f"[ALPHA JOB] quota {trade_count}/{agent.QUOTA_MIN_TRADES} ยังไม่ครบ — skip full_check", flush=True)
        return
    print(f"[ALPHA JOB] quota ครบ ({trade_count}/{agent.QUOTA_MIN_TRADES}) — trigger full_check()", flush=True)
    try:
        agent.full_check()
        _market_cache.clear()
    except Exception as e:
        print(f"[ALPHA JOB ERROR] {e}", flush=True)


def _tp_sl_run():
    agent.check_tp_sl_alert()


scheduler = BackgroundScheduler(timezone="UTC")

# fast_check ทุก 5 นาที — เริ่มทันที (5 วินาทีหลัง start เพื่อรอ server พร้อม)
scheduler.add_job(_fast_check_run, "interval", minutes=5, id="fast_check_job",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(timezone.utc) + timedelta(seconds=5))

# full_check ทุก 45 นาที — quota-gated (ฟังก์ชันตรวจเองก่อนรัน)
scheduler.add_job(_alpha_run, "interval", minutes=45, id="alpha_job",
                  max_instances=1, coalesce=True)

# TP/SL monitor ทุก 5 นาที — stagger 2.5 นาทีไม่ให้ชนกับ fast_check_job
scheduler.add_job(_tp_sl_run, "interval", minutes=5, id="tp_sl_monitor",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2, seconds=30))

scheduler.start()

# Set initial next_run_at after scheduler starts
_job = scheduler.get_job("fast_check_job")
if _job and _job.next_run_time:
    _next_run_at = _job.next_run_time

# ─── Manual DB Reset (เรียกผ่าน POST /api/admin/reset เท่านั้น) ──────────────

_reset_status = {"state": "idle", "ran_at": None, "error": None}


def _daily_reset():
    global _reset_status
    _reset_status = {"state": "running", "ran_at": None, "error": None}
    try:
        print("[RESET] Starting database reset...", flush=True)
        conn = agent._get_db()
        try:
            if agent._DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM trades")
                    cur.execute("DELETE FROM news_cache")
                    cur.execute("DELETE FROM transactions")
                    cur.execute("UPDATE portfolio_config SET cash_balance = 1500 WHERE id = 1")
            else:
                conn.execute("DELETE FROM trades")
                conn.execute("DELETE FROM news_cache")
                conn.execute("DELETE FROM transactions")
                conn.execute("UPDATE portfolio_config SET cash_balance = 1500 WHERE id = 1")
            conn.commit()
        finally:
            conn.close()
        ran_at = datetime.now(ZoneInfo("Asia/Bangkok")).strftime("%Y-%m-%d %H:%M:%S")
        _reset_status = {"state": "done", "ran_at": ran_at, "error": None}
        print(f"[RESET] Done at {ran_at} (Bangkok time)", flush=True)
    except Exception as e:
        _reset_status = {"state": "error", "ran_at": None, "error": str(e)}
        print(f"[RESET ERROR] {e}", flush=True)

# ─── Helpers ────────────────────────────────────────────────────────────────

MACRO_SYMBOLS = {
    "dxy":   "DX-Y.NYB",
    "vix":   "^VIX",
    "us10y": "^TNX",
    "usdthb": "USDTHB=X",
}


def _safe(v, digits=3):
    try:
        f = float(v)
        import math
        return None if not math.isfinite(f) else round(f, digits)
    except Exception:
        return None


_market_cache: dict = {}   # { tf: {"data": ..., "expires": datetime} }
_sparkline_cache: dict = {}

def _get_cached(store, key, ttl_sec, build_fn):
    entry = store.get(key)
    if entry and datetime.now(timezone.utc) < entry["expires"]:
        return entry["data"]
    data = build_fn()
    store[key] = {"data": data, "expires": datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)}
    return data


def _build_market_snapshot():
    last = agent._last_run_data
    if not last:
        raise RuntimeError("ยังไม่มีข้อมูล — รอให้ Agent รันก่อน (ประมาณ 1 นาทีหลัง server start)")

    ind   = last["row"]
    ohlcv = last["ohlcv"]
    macro = last["macro"]

    gold_now_thb = buy_back_thb = None
    gold_thb = last.get("gold_thb")
    if not gold_thb:
        try:
            gold_thb = agent.fetch_current_gold_price()
        except Exception:
            gold_thb = None
    if gold_thb:
        gold_now_thb = gold_thb.get("sell")  # ราคาที่ร้านขายออก = ราคาที่คุณซื้อ
        buy_back_thb = gold_thb.get("buy")   # ราคาที่ร้านรับซื้อ = ราคาที่คุณขายได้

    price    = float(ind["Close"])
    bb_upper = float(ind["BB_Upper"])
    bb_lower = float(ind["BB_Lower"])
    bb_mid   = float(ind["BB_Mid"])

    if price >= bb_upper:
        bb_status = "Upper Band"
    elif price <= bb_lower:
        bb_status = "Lower Band"
    else:
        bb_status = "กลาง Band"

    ma_signal = "Golden Cross" if ind["MA_Signal"] == 1 else "Death Cross"

    import math
    hi  = float(ohlcv["High"].max()) if not ohlcv.empty else price
    lo  = float(ohlcv["Low"].min())  if not ohlcv.empty else price
    # Guard: max/min บน DataFrame ที่มีแต่ NaN คืน inf/-inf
    if not math.isfinite(hi) or not math.isfinite(lo):
        hi = lo = price
    fibo_pct = round(((hi - price) / (hi - lo)) * 100, 1) if (hi - lo) > 0 else 0

    prev_close = float(ohlcv["Close"].iloc[-2]) if len(ohlcv) >= 2 else price

    close_vals = [_safe(v) for v in ohlcv["Close"]] if not ohlcv.empty else []
    timestamps = [str(t)[:16] for t in ohlcv.index] if not ohlcv.empty else []

    # คำนวณ EMA และ Bollinger Bands บน historical OHLCV เพื่อวาด chart lines
    def _series(s):
        return [_safe(v, 3) for v in s]

    if not ohlcv.empty:
        _close = ohlcv["Close"]
        _ema14  = _close.ewm(span=14, adjust=False).mean()
        _ema30  = _close.ewm(span=30, adjust=False).mean()
        _bb_mid = _close.rolling(window=20).mean()
        _bb_std = _close.rolling(window=20).std()
        chart_ema14    = _series(_ema14)
        chart_ema30    = _series(_ema30)
        chart_bb_mid   = _series(_bb_mid)
        chart_bb_upper = _series(_bb_mid + 2 * _bb_std)
        chart_bb_lower = _series(_bb_mid - 2 * _bb_std)
    else:
        chart_ema14 = chart_ema30 = chart_bb_mid = chart_bb_upper = chart_bb_lower = []

    return {
        "updated_at": datetime.now(_TZ_THAI).strftime("%H:%M:%S"),
        "timeframe":  "30M",   # ข้อมูลจาก run_agent() ซึ่งใช้ 30m เสมอ
        "prices": {
            "xauusd":        _safe(price),
            "xauusd_change": round(price - prev_close, 3),
            "gold_now_thb":  gold_now_thb,
            "buy_back_thb":  buy_back_thb,
        },
        "indicators": {
            "rsi":              _safe(ind.get("RSI"), 1),
            "ema14":            _safe(ind.get("EMA_14"), 1),
            "ema30":            _safe(ind.get("EMA_30"), 1),
            "ma_signal":        ma_signal,
            "macd_histogram":   _safe(ind.get("MACD_Histogram"), 2),
            "macd_line":        _safe(ind.get("MACD_Line"), 2),
            "macd_signal_line": _safe(ind.get("MACD_Signal"), 2),
            "bb_upper":         _safe(bb_upper),
            "bb_lower":         _safe(bb_lower),
            "bb_mid":           _safe(bb_mid),
            "bb_status":        bb_status,
            "atr":              _safe(ind.get("ATR_14"), 1),
            "fibo_50":          _safe(ind.get("Fibo_50"), 1),
            "fibo_61_8":        _safe(ind.get("Fibo_61_8"), 1),
            "fibo_high":        round(hi, 1),
            "fibo_low":         round(lo, 1),
            "fibo_pct":         fibo_pct,
            "spread":           _safe(ind.get("Spread"), 2),
            "avg_spread":       _safe(ind.get("Avg_Spread"), 2),
            "roc14":            _safe(ind.get("ROC_14"), 2),
        },
        "macro": {
            "dxy":         macro.get("DXY", "N/A"),
            "vix":         macro.get("VIX", "N/A"),
            "us10y":       macro.get("US_10Y_Yield", "N/A"),
            "usd_thb":     macro.get("USD_THB", "N/A"),
            "roc_usd_thb": macro.get("ROC_USD_THB", "N/A"),
        },
        "chart": {
            "timestamps": timestamps,
            "close":      close_vals,
            "ema14":      chart_ema14,
            "ema30":      chart_ema30,
            "bb_upper":   chart_bb_upper,
            "bb_lower":   chart_bb_lower,
            "bb_mid":     chart_bb_mid,
        },
    }


def _macro_sparklines():
    """Return 30-day daily history for DXY, VIX, US10Y, USDTHB as sparklines."""
    out = {}
    for key, sym in MACRO_SYMBOLS.items():
        try:
            hist = yf.Ticker(sym).history(period="30d", interval="1d")
            vals = [_safe(v, 4) for v in hist["Close"]]
            out[key] = vals
        except Exception:
            out[key] = []
    return out


# ─── Routes ─────────────────────────────────────────────────────────────────

@app.route("/health")
def health():
    """Railway health check — ตอบ 200 เสมอถ้า process ยังอยู่"""
    return jsonify({"ok": True, "status": "healthy"})


@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/api/market")
def api_market():
    """Price + indicators + macro + chart (30M data from last run_agent)."""
    try:
        data = _get_cached(_market_cache, "30M", 1200, _build_market_snapshot)
        return jsonify({"ok": True, "data": data})
    except RuntimeError as e:
        # ข้อมูลยังไม่พร้อม (agent ยังไม่ได้รันครั้งแรก) — 503 ไม่มี trace
        return jsonify({"ok": False, "loading": True, "error": str(e)}), 503
    except Exception as e:
        tb = traceback.format_exc()
        print(f"[ERROR /api/market] {e}\n{tb}", flush=True)
        return jsonify({"ok": False, "error": str(e), "trace": tb}), 500


@app.route("/api/debug-market")
def api_debug_market():
    """Debug endpoint — แสดงข้อมูลจาก _last_run_data ของ run_agent()"""
    last = agent._last_run_data
    if not last:
        return jsonify({"ok": False, "error": "ยังไม่มีข้อมูล — รอให้ Agent รันก่อน"}), 503
    try:
        ohlcv = last["ohlcv"]
        return jsonify({"ok": True, "steps": {
            "fetched_at":      str(last.get("fetched_at")),
            "fetch_indicators": {k: str(v)[:40] for k, v in last["row"].items()},
            "td_ohlcv":        f"rows={len(ohlcv)}, cols={list(ohlcv.columns)}",
            "macro":           {k: str(v)[:20] for k, v in last["macro"].items()},
            "hsh":             last.get("gold_thb"),
        }})
    except Exception as e:
        tb = traceback.format_exc()
        return jsonify({"ok": False, "error": str(e), "trace": tb}), 500


@app.route("/api/run", methods=["POST"])
def api_force_run():
    """Manual trigger สำหรับ debug — force run_agent() ทันที แล้วคืน last_run_data summary"""
    import traceback as _tb
    try:
        agent.run_agent()
        last = agent._last_run_data
        return jsonify({
            "ok": True,
            "fetched_at": str(last.get("fetched_at", "")),
            "indicators": {k: str(v)[:30] for k, v in last.get("row", {}).items()},
            "macro": {k: str(v)[:20] for k, v in last.get("macro", {}).items()},
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "trace": _tb.format_exc()}), 500


@app.route("/api/macro-sparklines")
def api_macro_sparklines():
    """30-day sparkline data for macro indicators."""
    try:
        data = _get_cached(_sparkline_cache, "sparklines", 3600, _macro_sparklines)
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/news")
def api_news():
    """Latest news from Yahoo and Finnhub with sentiment — read from last run_agent() data."""
    try:
        last = agent._last_run_data
        if not last or "news" not in last:
            return jsonify({"ok": False, "loading": True, "error": "ยังไม่มีข้อมูลข่าว — รอให้ Agent รันก่อน"}), 503
        news = last["news"]
        return jsonify({"ok": True, "data": {
            "yahoo":   news.get("Yahoo_Gold", []),
            "finnhub": news.get("Finnhub_Macro", []),
        }})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/sync-cash", methods=["POST"])
def api_sync_cash():
    """Sync cash balance จากธนาคารจริง — POST {"amount": 1490.23}"""
    try:
        body = request.get_json(force=True) or {}
        amount = float(body.get("amount", -1))
        if amount < 0:
            return jsonify({"ok": False, "error": "amount ต้องมากกว่า 0"}), 400
        agent.save_cash_balance(amount)
        return jsonify({"ok": True, "cash_balance": amount})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/decision", methods=["POST"])
def api_decision():
    """Run the full LLM agent → trading signal."""
    try:
        decision = agent.run_agent()
        return jsonify({"ok": True, "data": decision})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


@app.route("/api/latest-decision")
def api_latest_decision():
    """Return the most recent trade decision + next scheduled run time."""
    try:
        history = agent.load_history()
        trades  = history.get("trades", [])
        latest  = trades[0] if trades else None
        with _scheduler_lock:
            next_run     = _next_run_at.astimezone(_TZ_THAI).isoformat() if _next_run_at else None
            agent_status = dict(_agent_status)
        return jsonify({"ok": True, "data": {"decision": latest, "next_run_at": next_run, "agent_status": agent_status}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/history")

def api_history():
    """Saved trade history."""
    try:
        history = agent.load_history()
        return jsonify({"ok": True, "data": history})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/transactions", methods=["GET"])
def api_get_transactions():
    """Return transactions in reverse chronological order (max 200 rows)."""
    try:
        conn = agent._get_db()
        try:
            if agent._DB_IS_POSTGRES:
                import psycopg2.extras as _pge
                with conn.cursor(cursor_factory=_pge.RealDictCursor) as cur:
                    cur.execute("SELECT * FROM transactions ORDER BY id DESC LIMIT 200")
                    rows = [dict(r) for r in cur.fetchall()]
            else:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM transactions ORDER BY id DESC LIMIT 200"
                ).fetchall()]
        finally:
            conn.close()
        return jsonify({"ok": True, "data": {"transactions": rows}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/transactions", methods=["POST"])
def api_post_transaction():
    """Add a new transaction and auto-adjust cash balance."""
    try:
        body           = request.get_json(force=True)
        raw_ts         = body.get("timestamp")
        txn_type       = str(body.get("type", "BUY")).upper()
        gold_weight    = float(body.get("gold_weight", 0))
        price_per_unit = float(body.get("price_per_unit", 0))
        note           = str(body.get("note", ""))[:500]   # จำกัด 500 chars ป้องกัน input ยาวผิดปกติ
        if raw_ts:
            try:
                parsed_ts = datetime.fromisoformat(str(raw_ts))
            except ValueError:
                return jsonify({"ok": False, "error": "timestamp format ไม่ถูกต้อง"}), 400
            if parsed_ts.tzinfo is not None:
                parsed_ts = parsed_ts.astimezone(_TZ_THAI).replace(tzinfo=None)
            ts = parsed_ts.isoformat(timespec="seconds")
        else:
            ts = datetime.now(_TZ_THAI).replace(tzinfo=None).isoformat(timespec="seconds")

        if txn_type not in ("BUY", "SELL"):
            return jsonify({"ok": False, "error": "type ต้องเป็น BUY หรือ SELL"}), 400
        if gold_weight <= 0 or price_per_unit <= 0:
            return jsonify({"ok": False, "error": "gold_weight และ price_per_unit ต้องมากกว่า 0"}), 400

        txn_value  = gold_weight * price_per_unit
        cash_delta = -txn_value if txn_type == "BUY" else txn_value

        with _portfolio_lock:   # serialize concurrent writes เพื่อป้องกัน cash_balance ติดลบ
            conn = agent._get_db()
            ph   = "%s" if agent._DB_IS_POSTGRES else "?"
            ins  = f"INSERT INTO transactions (timestamp, type, gold_weight, price_per_unit, note) VALUES ({ph},{ph},{ph},{ph},{ph})"
            try:
                if agent._DB_IS_POSTGRES:
                    with conn.cursor() as cur:
                        cur.execute(ins, (ts, txn_type, gold_weight, price_per_unit, note))
                        cur.execute(
                            f"UPDATE portfolio_config SET cash_balance = GREATEST(0, cash_balance + {ph}) WHERE id = 1",
                            (cash_delta,)
                        )
                else:
                    conn.execute(ins, (ts, txn_type, gold_weight, price_per_unit, note))
                    conn.execute(
                        f"UPDATE portfolio_config SET cash_balance = MAX(0, cash_balance + {ph}) WHERE id = 1",
                        (cash_delta,)
                    )
                conn.commit()
            finally:
                conn.close()

        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/transactions/<int:txn_id>", methods=["DELETE"])
def api_delete_transaction(txn_id):
    """Delete a transaction and recalculate cash balance from all remaining transactions."""
    try:
        with _portfolio_lock:
            conn = agent._get_db()
            ph   = "%s" if agent._DB_IS_POSTGRES else "?"
            try:
                # ตรวจว่า transaction มีอยู่จริง
                if agent._DB_IS_POSTGRES:
                    import psycopg2.extras as _pge
                    with conn.cursor(cursor_factory=_pge.RealDictCursor) as cur:
                        cur.execute(f"SELECT id FROM transactions WHERE id={ph}", (txn_id,))
                        row = cur.fetchone()
                else:
                    row = conn.execute(
                        f"SELECT id FROM transactions WHERE id={ph}", (txn_id,)
                    ).fetchone()

                if not row:
                    return jsonify({"ok": False, "error": "ไม่พบรายการ"}), 404

                # ลบ transaction
                if agent._DB_IS_POSTGRES:
                    with conn.cursor() as cur:
                        cur.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
                else:
                    conn.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
                conn.commit()
            finally:
                conn.close()

        # Recalculate cash = initial_cash - sum(BUY value) + sum(SELL value)
        import os as _os
        initial_cash = float(_os.getenv("INITIAL_CASH", "1500"))
        conn2 = agent._get_db()
        try:
            if agent._DB_IS_POSTGRES:
                with conn2.cursor() as cur:
                    cur.execute("SELECT type, gold_weight, price_per_unit FROM transactions")
                    rows = cur.fetchall()
            else:
                rows = conn2.execute("SELECT type, gold_weight, price_per_unit FROM transactions").fetchall()
        finally:
            conn2.close()

        net = 0.0
        for r in rows:
            val = float(r[1]) * float(r[2])
            net += val if r[0] == "SELL" else -val
        new_cash = max(0.0, round(initial_cash + net, 2))
        agent.save_cash_balance(new_cash)

        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/portfolio")
def api_portfolio():
    """Compute portfolio summary from transactions + current gold price."""
    try:
        portfolio = agent.fetch_portfolio()
        current_gold_thb = None
        pnl_thb   = None
        pnl_pct   = None
        current_value_thb = None
        if portfolio["total_gold"] > 0:
            try:
                gold_thb = agent._last_run_data.get("gold_thb") if agent._last_run_data else None
                if gold_thb:
                    current_gold_thb  = gold_thb.get("buy")
                    current_value_thb = round(portfolio["total_gold"] * current_gold_thb)
                    cost_value        = portfolio["total_gold"] * portfolio["avg_cost"]
                    pnl_thb  = round(current_value_thb - cost_value)
                    pnl_pct  = round((pnl_thb / cost_value) * 100, 2) if cost_value > 0 else 0
            except Exception as ex:
                print(f"[WARN] portfolio price calc: {ex}")
        return jsonify({"ok": True, "data": {
            **portfolio,
            "current_gold_thb":  current_gold_thb,
            "current_value_thb": current_value_thb,
            "pnl_thb":           pnl_thb,
            "pnl_pct":           pnl_pct,
        }})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500




@app.route("/api/admin/reset", methods=["POST"])
def api_admin_reset():
    """Reset ฐานข้อมูลทั้งหมด (trades, transactions, news_cache) และตั้ง cash_balance = 1500"""
    t = threading.Thread(target=_daily_reset, daemon=True)
    t.start()
    return jsonify({"ok": True, "message": "reset started"})


@app.route("/api/admin/reset-status", methods=["GET"])
def api_admin_reset_status():
    return jsonify({"ok": True, "data": _reset_status})


@app.route("/api/admin/cleanup-hold", methods=["POST"])
def api_cleanup_hold():
    """ลบ HOLD records ที่อยู่นอก session (ตลาดปิด) ออกจาก DB"""
    try:
        conn = agent._get_db()
        ph   = "%s" if agent._DB_IS_POSTGRES else "?"
        keywords = ("%ตลาดปิด%", "%นอก session%", "%Outside all%", "%นอก Survival%")
        try:
            if agent._DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM trades WHERE action = 'HOLD' AND ("
                        "reasoning LIKE %s OR reasoning LIKE %s OR reasoning LIKE %s OR reasoning LIKE %s)",
                        keywords
                    )
                    deleted = cur.rowcount
            else:
                cur = conn.execute(
                    "DELETE FROM trades WHERE action = 'HOLD' AND ("
                    "reasoning LIKE ? OR reasoning LIKE ? OR reasoning LIKE ? OR reasoning LIKE ?)",
                    keywords
                )
                deleted = cur.rowcount
            conn.commit()
        finally:
            conn.close()
        return jsonify({"ok": True, "deleted": deleted})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/portfolio/cash", methods=["GET"])
def api_get_cash():
    try:
        pf = agent.fetch_portfolio()
        return jsonify({"ok": True, "data": {"cash_balance": pf["cash_balance"]}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/portfolio/cash", methods=["POST"])
def api_set_cash():
    """ตั้งค่า cash balance โดยตรง (ใช้แก้ไขยอดที่ผิดพลาด)"""
    try:
        body    = request.get_json(force=True)
        amount  = float(body.get("cash_balance", 0))
        if amount < 0:
            return jsonify({"ok": False, "error": "cash_balance ต้องเป็นค่าบวก"}), 400
        agent.save_cash_balance(amount)
        return jsonify({"ok": True, "data": {"cash_balance": amount}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500




@app.route("/api/gold-price")
def api_gold_price():
    try:
        data = agent.fetch_current_gold_price()
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5000))
    print(f"Gold Trade Dashboard  ->  http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
