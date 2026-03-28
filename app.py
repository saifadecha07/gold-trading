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

import yfinance as yf
import gold_agent as agent

app = Flask(__name__, static_folder=".", static_url_path="")
CORS(app)

# ─── Hourly scheduler ────────────────────────────────────────────────────────

_next_run_at: datetime = None   # UTC time of next scheduled run


def _scheduled_run():
    """Run agent every hour to generate trading signal."""
    global _next_run_at
    try:
        print(f"[SCHEDULER] Running signal agent...")
        agent.run_agent()
    except Exception as e:
        print(f"[SCHEDULER ERROR] {e}")
    finally:
        # Record next run time
        from apscheduler.schedulers.background import BackgroundScheduler as _BS
        job = scheduler.get_job("hourly_agent")
        if job and job.next_run_time:
            _next_run_at = job.next_run_time


scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(_scheduled_run, "interval", hours=1, id="hourly_agent",
                  max_instances=1, coalesce=True,
                  next_run_time=datetime.now(timezone.utc))
scheduler.start()
# Set initial next_run_at after scheduler starts
_job = scheduler.get_job("hourly_agent")
if _job and _job.next_run_time:
    _next_run_at = _job.next_run_time

# ─── Helpers ────────────────────────────────────────────────────────────────

TIMEFRAME_MAP = {
    "30M": ("5d",  "30m"),
    "1H":  ("30d", "1h"),
    "4H":  ("60d", "4h"),
    "D1":  ("1y",  "1d"),
    "W1":  ("5y",  "1wk"),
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
    period, interval = TIMEFRAME_MAP.get(tf, ("60d", "4h"))
    df    = agent.fetch_gold_data(period=period, interval=interval)
    macro = agent.fetch_macro_data()
    df    = agent.calculate_indicators(df)
    row   = df.iloc[-1]

    # Chart (last 200 candles)
    cdf = df.tail(200)
    chart = {
        "timestamps": [str(t)[:16] for t in cdf.index],
        "close":      [_safe(v) for v in cdf["Close"]],
        "ema14":      [_safe(v) for v in cdf["EMA_14"]],
        "ema30":      [_safe(v) for v in cdf["EMA_30"]],
        "bb_upper":   [_safe(v) for v in cdf["BB_Upper"]],
        "bb_lower":   [_safe(v) for v in cdf["BB_Lower"]],
        "bb_mid":     [_safe(v) for v in cdf["BB_Mid"]],
    }

    price    = _safe(row["Close"])
    bb_upper = _safe(row["BB_Upper"])
    bb_lower = _safe(row["BB_Lower"])
    bb_mid   = _safe(row["BB_Mid"])

    if price >= bb_upper:
        bb_status = "Upper Band"
    elif price <= bb_lower:
        bb_status = "Lower Band"
    else:
        bb_status = "กลาง Band"

    ma_signal = "Golden Cross" if float(row["MA_Signal"]) == 1 else "Death Cross"

    hi  = float(df["High"].rolling(50).max().iloc[-1])
    lo  = float(df["Low"].rolling(50).min().iloc[-1])
    fibo_pct = round(((hi - price) / (hi - lo)) * 100, 1) if (hi - lo) > 0 else 0

    usd_thb = macro.get("USD_THB", 33.0)
    try:
        gold_now_thb = round(price * float(usd_thb) / 31.1035 * 0.965 / 100) * 100
        buy_back_thb = gold_now_thb - 100
    except Exception:
        gold_now_thb = None
        buy_back_thb = None

    prev_close = _safe(df["Close"].iloc[-2])

    return {
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "timeframe":  tf,
        "prices": {
            "xauusd":        price,
            "xauusd_change": round(price - prev_close, 3) if prev_close else 0,
            "gold_now_thb":  gold_now_thb,
            "buy_back_thb":  buy_back_thb,
        },
        "indicators": {
            "rsi":              _safe(row["RSI"], 1),
            "ema14":            _safe(row["EMA_14"], 1),
            "ema30":            _safe(row["EMA_30"], 1),
            "ma_signal":        ma_signal,
            "macd_histogram":   _safe(row["MACD_Histogram"], 2),
            "macd_line":        _safe(row["MACD_Line"], 2),
            "macd_signal_line": _safe(row["MACD_Signal"], 2),
            "bb_upper":         bb_upper,
            "bb_lower":         bb_lower,
            "bb_mid":           bb_mid,
            "bb_status":        bb_status,
            "atr":              _safe(row["ATR_14"], 1),
            "fibo_50":          _safe(row["Fibo_50"], 1),
            "fibo_61_8":        _safe(row["Fibo_61_8"], 1),
            "fibo_high":        round(hi, 1),
            "fibo_low":         round(lo, 1),
            "fibo_pct":         fibo_pct,
            "spread":           _safe(row["Spread"], 2),
            "avg_spread":       _safe(row["Avg_Spread"], 2),
            "roc14":            _safe(row["ROC_14"], 2),
        },
        "macro": {
            "dxy":         macro.get("DXY", "N/A"),
            "vix":         macro.get("VIX", "N/A"),
            "us10y":       macro.get("US_10Y_Yield", "N/A"),
            "usd_thb":     macro.get("USD_THB", "N/A"),
            "roc_usd_thb": macro.get("ROC_USD_THB", "N/A"),
        },
        "chart": chart,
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
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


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
    """Latest news from all 3 sources — served from cache, fetches only when expired."""
    try:
        yahoo   = agent._cached("yahoo",        30,  lambda: agent.get_yahoo_gold_news(limit=4))
        finnhub = agent._cached("finnhub",       60,  lambda: agent.get_finnhub_market_news(limit=4))
        alphav  = agent._cached("alphavantage",  80, lambda: agent.get_alphavantage_gold_news(limit=4))
        return jsonify({"ok": True, "data": {
            "yahoo": yahoo, "finnhub": finnhub, "alphavantage": alphav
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
        next_run = _next_run_at.isoformat() if _next_run_at else None
        return jsonify({"ok": True, "data": {"decision": latest, "next_run_at": next_run}})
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


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5000))
    print(f"Gold Trade Dashboard  ->  http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
