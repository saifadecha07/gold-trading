"""APScheduler wiring — runs use cases on schedule."""
from __future__ import annotations
import threading
from datetime import datetime, timezone, timedelta
from apscheduler.schedulers.background import BackgroundScheduler


_status = {"state": "idle", "error": None}
_lock = threading.Lock()


def create_scheduler(signal_use_case, tp_sl_use_case) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")

    def _run_signal():
        with _lock:
            _status.update({"state": "running", "error": None})
        try:
            signal_use_case.execute()
            with _lock:
                _status.update({"state": "success", "error": None})
        except Exception as e:
            with _lock:
                _status.update({"state": "error", "error": str(e)})
            print(f"[SCHEDULER ERROR] {e}")

    def _run_tp_sl():
        try:
            tp_sl_use_case.execute()
        except Exception as e:
            print(f"[TP/SL MONITOR ERROR] {e}")

    scheduler.add_job(
        _run_signal, "interval", minutes=30, id="signal_agent",
        max_instances=1, coalesce=True,
        next_run_time=datetime.now(timezone.utc) + timedelta(seconds=5),
    )
    scheduler.add_job(
        _run_tp_sl, "interval", minutes=5, id="tp_sl_monitor",
        max_instances=1, coalesce=True,
    )
    return scheduler


def get_status() -> dict:
    with _lock:
        return dict(_status)
