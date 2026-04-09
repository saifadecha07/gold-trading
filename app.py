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
_scheduler_lock  = threading.Lock()   # ป้องกัน race บน _next_run_at / _agent_status
_portfolio_lock  = threading.Lock()   # serialize concurrent BUY/SELL transaction writes


def _scheduled_run():
    """Run agent every 30 minutes to generate trading signal."""
    global _next_run_at, _agent_status
    with _scheduler_lock:
        _agent_status = {"state": "running", "error": None}
    try:
        print(f"[SCHEDULER] Running signal agent...", flush=True)
        agent.run_agent()
        with _scheduler_lock:
            _agent_status = {"state": "success", "error": None}
            _market_cache.clear()  # flush stale market data so next /api/market request fetches fresh
        print(f"[SCHEDULER] Market cache cleared.", flush=True)
    except Exception as e:
        with _scheduler_lock:
            _agent_status = {"state": "error", "error": str(e)}
        print(f"[SCHEDULER ERROR] {e}", flush=True)
    finally:
        job = scheduler.get_job("signal_agent")
        next_t = job.next_run_time if (job and job.next_run_time) else datetime.now(timezone.utc) + timedelta(minutes=30)
        with _scheduler_lock:
            _next_run_at = next_t


scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(_scheduled_run, "interval", minutes=30, id="signal_agent",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(timezone.utc) + timedelta(minutes=1))
scheduler.add_job(agent.check_tp_sl_alert, "interval", minutes=5, id="tp_sl_monitor",
                  max_instances=1, coalesce=True)
scheduler.start()
# Set initial next_run_at after scheduler starts
_job = scheduler.get_job("signal_agent")
if _job and _job.next_run_time:
    _next_run_at = _job.next_run_time

# ─── Helpers ────────────────────────────────────────────────────────────────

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
_accuracy_cache: dict = {}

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
        gold_now_thb = gold_thb.get("buy")
        buy_back_thb = gold_thb.get("sell")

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
    """Price + indicators + macro + chart (30M data from last run_agent)."""
    try:
        data = _get_cached(_market_cache, "30M", 1200, _build_market_snapshot)
        return jsonify({"ok": True, "data": data})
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
            return jsonify({"ok": False, "error": "ยังไม่มีข้อมูลข่าว — รอให้ Agent รันก่อน"}), 503
        news = last["news"]
        return jsonify({"ok": True, "data": {
            "yahoo":   news.get("Yahoo_Gold", []),
            "finnhub": news.get("Finnhub_Macro", []),
        }})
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
    """Delete a transaction and reverse its cash effect."""
    try:
        with _portfolio_lock:   # serialize กับ POST transaction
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

                txn_value  = float(row["gold_weight"]) * float(row["price_per_unit"])
                cash_delta = txn_value if row["type"] == "BUY" else -txn_value  # reverse effect

                if agent._DB_IS_POSTGRES:
                    with conn.cursor() as cur:
                        cur.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
                        cur.execute(
                            f"UPDATE portfolio_config SET cash_balance = GREATEST(0, cash_balance + {ph}) WHERE id = 1",
                            (cash_delta,)
                        )
                else:
                    conn.execute(f"DELETE FROM transactions WHERE id={ph}", (txn_id,))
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


@app.route("/api/prediction-accuracy")
def api_prediction_accuracy():
    """Compare AI decisions against price 2h later (4 x 30m candles) — near real-time."""
    CANDLES_AHEAD = 1  # 1 × 30m = 30 นาที

    def _build():
        history = agent.load_history()
        trades  = history.get("trades", [])
        empty   = {"trades": [], "summary": {"total": 0, "actionable": 0, "correct": 0, "accuracy_pct": None}}
        if not trades:
            return empty

        df = agent._td_ohlcv("30min", outputsize=500)
        if df.empty:
            return empty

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
                ts  = pd.to_datetime(ts_str).tz_localize("Asia/Bangkok").tz_convert("UTC")
                pos = df.index.searchsorted(ts)
                if pos >= len(df):
                    pos = len(df) - 1
                price_at = float(df["Close"].iloc[pos])
                entry["price_at"] = round(price_at, 2)

                check_pos = pos + CANDLES_AHEAD
                if check_pos < len(df) and price_at > 0:
                    price_next = float(df["Close"].iloc[check_pos])
                    pct        = (price_next - price_at) / price_at * 100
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
        return {
            "trades": results,
            "summary": {
                "total":        len(trades),
                "actionable":   actionable,
                "correct":      correct,
                "accuracy_pct": acc,
            },
        }

    try:
        data = _get_cached(_accuracy_cache, "accuracy", 300, _build)  # cache 5 นาที
        return jsonify({"ok": True, "data": data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


@app.route("/api/portfolio/cash", methods=["GET"])
def api_get_cash():
    try:
        pf = agent.fetch_portfolio()
        return jsonify({"ok": True, "data": {"cash_balance": pf["cash_balance"]}})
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
