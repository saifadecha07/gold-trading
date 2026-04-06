"""
Flask API backend — wraps gold_agent.py and serves data to the HTML frontend.
Run:  python app.py
Deps: pip install flask flask-cors APScheduler
"""
from flask import Flask, jsonify, request
from flask_cors import CORS
import traceback
from datetime import datetime, timezone, timedelta
from apscheduler.schedulers.background import BackgroundScheduler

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

# ─── 30-min scheduler ────────────────────────────────────────────────────────

_next_run_at: datetime = None
_agent_status = {"state": "idle", "error": None}  # idle | running | success | error


def _scheduled_run():
    """Run agent every 30 minutes to generate trading signal."""
    global _next_run_at, _agent_status
    _agent_status = {"state": "running", "error": None}
    try:
        print(f"[SCHEDULER] Running signal agent...", flush=True)
        agent.run_agent()
        _agent_status = {"state": "success", "error": None}
    except Exception as e:
        _agent_status = {"state": "error", "error": str(e)}
        print(f"[SCHEDULER ERROR] {e}", flush=True)
    finally:
        job = scheduler.get_job("signal_agent")
        if job and job.next_run_time:
            _next_run_at = job.next_run_time
        else:
            _next_run_at = datetime.now(timezone.utc) + timedelta(minutes=30)


scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(_scheduled_run, "interval", minutes=30, id="signal_agent",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(timezone.utc) + timedelta(minutes=1))
scheduler.start()
# Set initial next_run_at after scheduler starts
_job = scheduler.get_job("signal_agent")
if _job and _job.next_run_time:
    _next_run_at = _job.next_run_time

# ─── Helpers ────────────────────────────────────────────────────────────────

# interval ใน yfinance-style (ใช้กับ fetch_indicators)
# Twelve Data ไม่รองรับ weekly บน free plan → W1 fallback → daily
TIMEFRAME_MAP = {
    "30M": "30m",
    "1H":  "1h",
    "4H":  "4h",
    "D1":  "1d",
    "W1":  "1d",
}

MACRO_SYMBOLS = {
    "dxy":   "DX-Y.NYB",
    "vix":   "^VIX",
    "us10y": "^TNX",
    "usdthb": "USDTHB=X",
}


def _safe(v, digits=3):
    try:
        return round(float(v), digits)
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


def _build_market_snapshot(tf="4H"):
    # interval ใน yfinance-style → แปลงเป็น Twelve Data format สำหรับ _td_ohlcv
    interval = TIMEFRAME_MAP.get(tf, "4h")
    td_int   = agent._TD_INTERVAL_MAP.get(interval, "4h")

    # 1. Indicators จาก Twelve Data (RSI, EMA, MACD, BB, ATR, ROC, Fibo, Spread)
    ind   = agent.fetch_indicators(interval)

    # 2. OHLCV ย้อนหลัง 60 candles สำหรับ sparklines + prev_close
    ohlcv = agent._td_ohlcv(td_int, outputsize=60)

    # 3. Macro (DXY, VIX, US10Y, USD/THB) จาก yfinance
    macro = agent.fetch_macro_data()

    # 4. ราคาทองไทย 96.5% จาก Hua Seng Heng (ตรงที่สุด) — fallback คำนวณจากสูตร
    try:
        hsh          = agent.fetch_current_gold_price()
        gold_now_thb = hsh["buy"]    # ราคาที่ร้านขายให้คุณ
        buy_back_thb = hsh["sell"]   # ราคาที่ร้านรับซื้อคืน
    except Exception as e:
        print(f"[WARN] HSH price: {e}")
        try:
            usd_thb      = float(macro.get("USD_THB", 33.0))
            gold_now_thb = round(float(ind["Close"]) * usd_thb / 31.1035 * 15.244 * 0.965 / 100) * 100
            buy_back_thb = gold_now_thb - 100
        except Exception:
            gold_now_thb = buy_back_thb = None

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

    hi  = float(ohlcv["High"].max()) if not ohlcv.empty else price
    lo  = float(ohlcv["Low"].min())  if not ohlcv.empty else price
    fibo_pct = round(((hi - price) / (hi - lo)) * 100, 1) if (hi - lo) > 0 else 0

    prev_close = float(ohlcv["Close"].iloc[-2]) if len(ohlcv) >= 2 else price

    close_vals = [_safe(v) for v in ohlcv["Close"]] if not ohlcv.empty else []
    timestamps = [str(t)[:16] for t in ohlcv.index] if not ohlcv.empty else []

    return {
        "updated_at": datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=7))).strftime("%H:%M:%S"),
        "timeframe":  tf,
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
            "ema14":      [None] * len(close_vals),
            "ema30":      [None] * len(close_vals),
            "bb_upper":   [None] * len(close_vals),
            "bb_lower":   [None] * len(close_vals),
            "bb_mid":     [None] * len(close_vals),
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

@app.route("/")
def index():
    return app.send_static_file("index.html")


@app.route("/api/market")
def api_market():
    """Price + indicators + macro + chart. Optional ?tf=1H|4H|D1|W1"""
    tf = request.args.get("tf", "4H").upper()
    try:
        data = _get_cached(_market_cache, tf, 1200, lambda: _build_market_snapshot(tf))
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        tb = traceback.format_exc()
        print(f"[ERROR /api/market tf={tf}] {e}\n{tb}", flush=True)
        return jsonify({"ok": False, "error": str(e), "trace": tb}), 500


@app.route("/api/debug-market")
def api_debug_market():
    """Debug endpoint — ทดสอบทีละ step เพื่อหา root cause ของ /api/market 500"""
    steps = {}
    try:
        steps["td_interval_map"] = "ok"
        interval = "4h"
        td_int   = agent._TD_INTERVAL_MAP.get(interval, "4h")
        steps["td_int"] = td_int

        steps["fetch_indicators"] = "calling..."
        ind = agent.fetch_indicators(interval)
        steps["fetch_indicators"] = {k: str(v)[:40] for k, v in ind.items()}

        steps["td_ohlcv"] = "calling..."
        ohlcv = agent._td_ohlcv(td_int, outputsize=5)
        steps["td_ohlcv"] = f"rows={len(ohlcv)}, cols={list(ohlcv.columns)}"

        steps["macro"] = "calling..."
        macro = agent.fetch_macro_data()
        steps["macro"] = {k: str(v)[:20] for k, v in macro.items()}

        steps["hsh"] = "calling..."
        hsh = agent.fetch_current_gold_price()
        steps["hsh"] = hsh

        return jsonify({"ok": True, "steps": steps})
    except Exception as e:
        tb = traceback.format_exc()
        print(f"[DEBUG-MARKET ERROR at {list(steps.keys())[-1]}] {e}\n{tb}", flush=True)
        return jsonify({"ok": False, "failed_at": list(steps.keys())[-1],
                        "error": str(e), "steps": steps, "trace": tb}), 500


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
    """Latest news from Yahoo and Finnhub — served from cache, fetches only when expired."""
    try:
        yahoo   = agent._cached("yahoo",   30, lambda: agent.get_yahoo_gold_news(limit=4))
        finnhub = agent._cached("finnhub", 60, lambda: agent.get_finnhub_market_news(limit=4))
        return jsonify({"ok": True, "data": {"yahoo": yahoo, "finnhub": finnhub}})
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
        next_run = _next_run_at.isoformat() if _next_run_at else None
        return jsonify({"ok": True, "data": {"decision": latest, "next_run_at": next_run, "agent_status": _agent_status}})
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
    """Return all transactions in reverse chronological order."""
    try:
        conn = agent._get_db()
        try:
            if agent._DB_IS_POSTGRES:
                import psycopg2.extras as _pge
                with conn.cursor(cursor_factory=_pge.RealDictCursor) as cur:
                    cur.execute("SELECT * FROM transactions ORDER BY id DESC")
                    rows = [dict(r) for r in cur.fetchall()]
            else:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM transactions ORDER BY id DESC"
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
        ts             = body.get("timestamp") or datetime.now().isoformat()
        txn_type       = str(body.get("type", "BUY")).upper()
        gold_weight    = float(body.get("gold_weight", 0))
        price_per_unit = float(body.get("price_per_unit", 0))
        note           = str(body.get("note", ""))
        if txn_type not in ("BUY", "SELL"):
            return jsonify({"ok": False, "error": "type ต้องเป็น BUY หรือ SELL"}), 400
        if gold_weight <= 0 or price_per_unit <= 0:
            return jsonify({"ok": False, "error": "gold_weight และ price_per_unit ต้องมากกว่า 0"}), 400

        txn_value = gold_weight * price_per_unit

        conn = agent._get_db()
        ph   = "%s" if agent._DB_IS_POSTGRES else "?"
        sql  = f"INSERT INTO transactions (timestamp, type, gold_weight, price_per_unit, note) VALUES ({ph},{ph},{ph},{ph},{ph})"
        try:
            if agent._DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute(sql, (ts, txn_type, gold_weight, price_per_unit, note))
            else:
                conn.execute(sql, (ts, txn_type, gold_weight, price_per_unit, note))
            conn.commit()
        finally:
            conn.close()

        # Auto-adjust cash balance
        pf = agent.fetch_portfolio()
        current_cash = pf["cash_balance"]
        if txn_type == "BUY":
            new_cash = max(0.0, current_cash - txn_value)
        else:
            new_cash = current_cash + txn_value
        agent.save_cash_balance(round(new_cash, 2))

        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/transactions/<int:txn_id>", methods=["DELETE"])
def api_delete_transaction(txn_id):
    """Delete a transaction and reverse its cash effect."""
    try:
        conn = agent._get_db()
        ph   = "%s" if agent._DB_IS_POSTGRES else "?"
        try:
            # Fetch transaction before deleting to reverse cash
            if agent._DB_IS_POSTGRES:
                import psycopg2.extras as _pge
                with conn.cursor(cursor_factory=_pge.RealDictCursor) as cur:
                    cur.execute(f"SELECT type, gold_weight, price_per_unit FROM transactions WHERE id={ph}", (txn_id,))
                    row = cur.fetchone()
                    row = dict(row) if row else None
            else:
                row = conn.execute(
                    f"SELECT type, gold_weight, price_per_unit FROM transactions WHERE id={ph}", (txn_id,)
                ).fetchone()
                row = dict(row) if row else None

            if not row:
                return jsonify({"ok": False, "error": "ไม่พบรายการ"}), 404

            if agent._DB_IS_POSTGRES:
                with conn.cursor() as cur:
                    cur.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
            else:
                conn.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
            conn.commit()
        finally:
            conn.close()

        # Reverse cash effect
        txn_value = float(row["gold_weight"]) * float(row["price_per_unit"])
        pf = agent.fetch_portfolio()
        current_cash = pf["cash_balance"]
        if row["type"] == "BUY":
            new_cash = current_cash + txn_value   # add back
        else:
            new_cash = max(0.0, current_cash - txn_value)  # deduct back
        agent.save_cash_balance(round(new_cash, 2))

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
                hsh              = agent.fetch_current_gold_price()
                current_gold_thb = hsh["buy"]    # ราคาซื้อ ณ ปัจจุบันจาก Hua Seng Heng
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


@app.route("/api/prediction-accuracy")
def api_prediction_accuracy():
    """Compare AI decisions against actual next-day price movement."""
    try:
        history = agent.load_history()
        trades  = history.get("trades", [])
        if not trades:
            return jsonify({"ok": True, "data": {"trades": [], "summary": {
                "total": 0, "actionable": 0, "correct": 0, "accuracy_pct": None
            }}})

        df = agent._td_ohlcv("1day", outputsize=200)
        if df.empty:
            return jsonify({"ok": True, "data": {"trades": [], "summary": {
                "total": 0, "actionable": 0, "correct": 0, "accuracy_pct": None
            }}})
        # ทำให้ index เป็น UTC-aware
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")

        results = []
        correct = 0
        actionable = 0

        for t in trades:
            action = t.get("action", "HOLD")
            ts_str = t.get("timestamp", "")
            entry = {
                "timestamp":  ts_str,
                "action":     action,
                "confidence": t.get("confidence_score"),
                "sl":         t.get("stop_loss_price"),
                "tp":         t.get("take_profit_price"),
                "price_at":   None,
                "price_next": None,
                "pct_change": None,
                "is_correct": None,
            }
            try:
                ts = pd.to_datetime(ts_str, utc=True)
                pos = df.index.searchsorted(ts)
                if pos >= len(df):
                    pos = len(df) - 1
                price_at   = float(df["Close"].iloc[pos])
                price_next = float(df["Close"].iloc[min(pos + 1, len(df) - 1)])
                pct        = (price_next - price_at) / price_at * 100

                entry["price_at"]   = round(price_at, 2)
                entry["price_next"] = round(price_next, 2)
                entry["pct_change"] = round(pct, 3)

                if action == "BUY":
                    entry["is_correct"] = pct > 0
                    actionable += 1
                    if pct > 0: correct += 1
                elif action == "SELL":
                    entry["is_correct"] = pct < 0
                    actionable += 1
                    if pct < 0: correct += 1
            except Exception:
                pass
            results.append(entry)

        acc = round(correct / actionable * 100, 1) if actionable > 0 else None
        return jsonify({"ok": True, "data": {
            "trades": results,
            "summary": {
                "total":        len(trades),
                "actionable":   actionable,
                "correct":      correct,
                "accuracy_pct": acc,
            }
        }})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


@app.route("/api/portfolio/cash", methods=["GET"])
def api_get_cash():
    try:
        pf = agent.fetch_portfolio()
        return jsonify({"ok": True, "data": {"cash_balance": pf["cash_balance"]}})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500




if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5000))
    print(f"Gold Trade Dashboard  ->  http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)